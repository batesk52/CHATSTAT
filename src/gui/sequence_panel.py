"""Sequencer panel for the EmStat Pico MUX16 (sequencer feature — Phase 3).

A PSTrace-"Scripts"-equivalent: saved presets are stacked as reorderable
step blocks and run back-to-back through the shared
:class:`~src.engine.measurement_engine.MeasurementEngine` via a
:class:`~src.engine.sequence_runner.SequenceRunner`.

The panel owns NO engine and NO serial I/O.  It takes the
:class:`~src.data.presets.PresetManager`, the engine, and a
connection-provider callable by injection from
:class:`~src.gui.main_window.MainWindow`, builds a ``SequenceRunner`` from
the current :class:`~src.data.sequence.Sequence` on Run, and wires the
runner's progress / finished / error signals back to the progress label
and the Run/Stop enabled-state.

Each step is an expandable :class:`~src.gui.sequence_step_widget.
SequenceStepWidget` stacked in a scroll area; the visual order IS the
sequence order (reorder via each block's buttons, read back via
:meth:`build_sequence`). Clicking a block expands it to a full editor for
the step's embedded config, so the sequence carries the values.
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from PyQt6.QtCore import pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.data.presets import PresetManager
from src.data.sequence import Sequence, SequenceStep
from src.engine.sequence_runner import SequenceRunner
from src.gui.parameter_form import (
    PARAM_LABELS,
    left_over_notice,
    optional_param_problem,
    with_form_names,
)
from src.gui.sequence_step_widget import SequenceStepWidget
from src.techniques.mains_cancel import cancel_mains, not_cancelled

logger = logging.getLogger(__name__)

# File dialog filter for sequence files (sequencer feature).
_SEQUENCE_FILE_FILTER = "MUX16 sequences (*.mux16seq)"
_SEQUENCE_FILE_SUFFIX = ".mux16seq"
# Run's question names this many steps, so that its buttons stay on the
# screen however long the sequence is.
_MAX_STEPS_NAMED = 3

# Type alias: a zero-arg callable returning the current connection (or
# None when disconnected).  Injected so the panel never owns the
# connection lifecycle.
ConnectionProvider = Callable[[], object]

# Type alias: a zero-arg callable returning ``(base_export_dir,
# auto_save_all)`` for per-step auto-save. ``auto_save_all`` mirrors the
# GUI auto-save toggle: when True every step writes into the base dir,
# when False nothing auto-saves (auto-save is fully opt-in). Injected so
# the panel never decides the policy itself.
ExportBaseProvider = Callable[[], tuple[Optional[str], bool]]


class SequencePanel(QWidget):
    """Reorderable list of preset steps with Run / Stop and persistence.

    The panel is a thin orchestrator: it composes a :class:`Sequence`
    from its visual row order, hands it to a :class:`SequenceRunner`
    built against the injected engine + connection, and reflects the
    runner's lifecycle in its progress label and button state.

    Signals:
        sequence_started(): Emitted when a run launches (so the main
            window can suppress its single-run export prompt and disable
            the Start control).
        sequence_stopped(): Emitted when a run finishes, errors, or is
            stopped (so the main window can restore its controls).

    Args:
        preset_manager: Store the step preset names resolve against.
            May be injected later via :meth:`set_preset_manager`.
        engine: Shared measurement engine.  May be injected later via
            :meth:`set_engine`.
        connection_provider: Zero-arg callable returning the current
            connection (or ``None``).  May be injected later via
            :meth:`set_connection_provider`.
        parent: Optional Qt parent.
    """

    sequence_started = pyqtSignal()
    # Emitted on EVERY terminal path — clean finish, user stop, or step
    # error — so the main window restores controls and offers to save the
    # retained step data in one place (no path can silently discard it).
    sequence_stopped = pyqtSignal()

    def __init__(
        self,
        preset_manager: Optional[PresetManager] = None,
        engine: Optional[object] = None,
        connection_provider: Optional[ConnectionProvider] = None,
        export_base_provider: Optional[ExportBaseProvider] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._preset_mgr = preset_manager
        self._engine = engine
        self._connection_provider = connection_provider
        self._export_base_provider = export_base_provider
        self._runner: Optional[SequenceRunner] = None
        self._start_guard: Optional[Callable[[], Optional[str]]] = None
        self._mains_provider: Callable[[], Optional[int]] = lambda: None
        # What the mains switch changed in the running sequence, or "".
        self._mains_line = ""
        self._setup_ui()
        self._update_buttons(running=False)

    # -- injection ---------------------------------------------------------

    def set_start_guard(
        self, guard: Optional[Callable[[], Optional[str]]]
    ) -> None:
        """Set a check run before a sequence starts (GUI thread).

        ``guard()`` returns a reason the instrument is in use (shown, and the
        sequence does not start) or None. None (the default) checks nothing.
        """
        self._start_guard = guard

    def set_mains_provider(
        self, provider: Callable[[], Optional[int]]
    ) -> None:
        """Inject what tells the mains frequency to cancel (None for off).

        Asked when a sequence starts; the steps themselves, and a saved
        sequence, keep the values they show.
        """
        self._mains_provider = provider

    def set_preset_manager(self, manager: PresetManager) -> None:
        """Inject (or replace) the PresetManager the steps resolve against."""
        self._preset_mgr = manager

    def set_engine(self, engine: object) -> None:
        """Inject (or replace) the shared measurement engine."""
        self._engine = engine

    def set_connection_provider(
        self, provider: ConnectionProvider
    ) -> None:
        """Inject (or replace) the connection-provider callable."""
        self._connection_provider = provider

    def set_export_base_provider(
        self, provider: ExportBaseProvider
    ) -> None:
        """Inject the callable that decides per-step auto-save.

        The provider returns ``(base_export_dir, auto_save_all)``: the
        root exports directory (or ``None`` to disable all writing) and
        whether every step should auto-save (the GUI toggle). Auto-save
        is fully opt-in; with the toggle off nothing auto-saves.
        """
        self._export_base_provider = provider

    # -- UI construction ---------------------------------------------------

    def _setup_ui(self) -> None:
        """Build the step list, add/remove controls, and Run/Stop row."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        layout.addWidget(
            QLabel("Sequence steps (click a step to expand & edit):")
        )

        # Scrollable stack of expandable step blocks; the visual order IS
        # the sequence order. Reorder/remove is via each block's buttons.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._steps_container = QWidget()
        self._steps_layout = QVBoxLayout(self._steps_container)
        self._steps_layout.setContentsMargins(0, 0, 0, 0)
        self._steps_layout.setSpacing(3)
        self._steps_layout.addStretch(1)  # keep blocks top-aligned
        scroll.setWidget(self._steps_container)
        layout.addWidget(scroll, 1)

        # Add row (removal is per-block).
        edit_row = QHBoxLayout()
        self._add_btn = QPushButton("Add step")
        self._add_btn.setToolTip("Add a step from the loaded presets")
        self._add_btn.clicked.connect(self._on_add_step)
        edit_row.addWidget(self._add_btn)
        edit_row.addStretch()
        layout.addLayout(edit_row)

        # Save / Load row.
        io_row = QHBoxLayout()
        self._save_btn = QPushButton("Save...")
        self._save_btn.setToolTip("Save this sequence to a *.mux16seq file")
        self._save_btn.clicked.connect(self._on_save_sequence)
        io_row.addWidget(self._save_btn)

        self._load_btn = QPushButton("Load...")
        self._load_btn.setToolTip("Load a *.mux16seq file")
        self._load_btn.clicked.connect(self._on_load_sequence)
        io_row.addWidget(self._load_btn)
        layout.addLayout(io_row)

        # Run / Stop row + progress label.
        run_row = QHBoxLayout()
        self._run_btn = QPushButton("Run")
        self._run_btn.setStyleSheet(
            "QPushButton { background-color: #2ca02c; color: white; "
            "font-weight: bold; padding: 6px; }"
        )
        self._run_btn.clicked.connect(self._on_run)
        run_row.addWidget(self._run_btn)

        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setStyleSheet(
            "QPushButton { background-color: #d62728; color: white; "
            "font-weight: bold; padding: 6px; }"
        )
        self._stop_btn.clicked.connect(self._on_stop)
        run_row.addWidget(self._stop_btn)
        layout.addLayout(run_row)

        self._progress_label = QLabel("Idle")
        self._progress_label.setWordWrap(True)
        self._progress_label.setStyleSheet(
            "color: #888; font-size: 11px;"
        )
        layout.addWidget(self._progress_label)

    # -- step model --------------------------------------------------------

    def _step_widgets(self) -> list[SequenceStepWidget]:
        """Return the step blocks in visual (sequence) order."""
        widgets: list[SequenceStepWidget] = []
        for i in range(self._steps_layout.count()):
            w = self._steps_layout.itemAt(i).widget()
            if isinstance(w, SequenceStepWidget):
                widgets.append(w)
        return widgets

    def _renumber(self) -> None:
        """Refresh each block's 1-based position label."""
        for i, w in enumerate(self._step_widgets()):
            w.set_index(i + 1)

    def add_step(self, step: SequenceStep) -> None:
        """Append a step block to the stack.

        Args:
            step: The :class:`SequenceStep` to add.
        """
        widget = SequenceStepWidget(step)
        widget.move_up.connect(self._on_move_up)
        widget.move_down.connect(self._on_move_down)
        widget.remove.connect(self._on_remove)
        # Insert before the trailing stretch so blocks stay top-aligned.
        self._steps_layout.insertWidget(
            self._steps_layout.count() - 1, widget
        )
        self._renumber()

    def build_sequence(self, name: str = "sequence") -> Sequence:
        """Compose a :class:`Sequence` from the current block order.

        Args:
            name: Display name for the sequence.

        Returns:
            A :class:`Sequence` whose ``steps`` match the visual order.
        """
        steps = [w.step() for w in self._step_widgets()]
        return Sequence(name=name, steps=steps)

    def step_problem(self) -> Optional[str]:
        """Name the first step whose optional setting cannot be used.

        A step's form may hold a measuring share that is not a number
        greater than 0 and less than 1, or samples per point that its
        t interval cannot be run with. Run and Save ask here first, so
        such a step is refused with its number and the name of the field,
        and is never run or saved with another value.

        Returns:
            One sentence that starts with the step's number, or ``None``.
        """
        for index, widget in enumerate(self._step_widgets(), start=1):
            step = widget.step()
            problem = optional_param_problem(step.technique, step.params)
            if problem:
                return f"Step {index}: {problem}"
        return None

    def left_over_notices(self) -> list[str]:
        """Name the steps whose last samples will not fill a point.

        Run says so before it starts; such a step is allowed. Call it when
        :meth:`step_problem` has found nothing.
        """
        mains_hz = self._mains_provider()
        notices = []
        for index, widget in enumerate(self._step_widgets(), start=1):
            step = widget.step()
            params = step.params
            if mains_hz is not None:
                params = cancel_mains(
                    step.technique,
                    params,
                    mains_hz,
                    n_channels=len(step.channels),
                ).params
            notice = left_over_notice(step.technique, params)
            if notice:
                notices.append(f"Step {index}: {notice}")
        return notices

    def mains_notices(self) -> list[str]:
        """Name the steps the mains switch is on for but cannot help."""
        mains_hz = self._mains_provider()
        if mains_hz is None:
            return []
        reasons = [
            not_cancelled(
                step.technique,
                step.params,
                mains_hz,
                n_channels=len(step.channels),
            )
            for step in (widget.step() for widget in self._step_widgets())
        ]
        return [
            f"Step {index}: {with_form_names(reason)}"
            for index, reason in enumerate(reasons, start=1)
            if reason
        ]

    @staticmethod
    def mains_changes(sequence: Sequence, mains_hz: Optional[int]) -> str:
        """Say which steps the mains switch runs with other settings.

        Returns:
            One line, or ``""`` when every step runs as it is set.
        """
        if mains_hz is None:
            return ""
        steps_with: dict[str, list[str]] = {}
        for index, step in enumerate(sequence.steps, start=1):
            changed = cancel_mains(
                step.technique,
                step.params,
                mains_hz,
                n_channels=len(step.channels),
            ).changed
            if changed:
                settings = ", ".join(
                    f"{PARAM_LABELS[name][0]} {value:g} "
                    f"{PARAM_LABELS[name][1]}".strip()
                    for name, value in changed.items()
                )
                steps_with.setdefault(settings, []).append(str(index))
        if not steps_with:
            return ""
        # The label before it counts runs, which repeats make more than steps.
        return f"Mains noise cancelling ({mains_hz} Hz), steps as listed: " + (
            "; ".join(
                f"step {', '.join(steps)} with {settings}"
                for settings, steps in steps_with.items()
            )
        ) + "."

    def load_sequence(self, sequence: Sequence) -> None:
        """Replace the stack with a sequence's steps.

        Args:
            sequence: The sequence whose steps populate the stack.
        """
        for w in self._step_widgets():
            self._steps_layout.removeWidget(w)
            w.deleteLater()
        for step in sequence.steps:
            self.add_step(self._upgrade_legacy_step(step))

    def _upgrade_legacy_step(self, step: SequenceStep) -> SequenceStep:
        """Embed a legacy reference step's config from the store, if possible.

        Older ``*.mux16seq`` files stored only a preset-name reference;
        embedding a full copy on load lets the step editor populate. Falls
        back to the original step when there is no store or the named
        preset is missing (it still runs by resolving against the store).

        Args:
            step: A loaded step (possibly legacy reference-only).

        Returns:
            An embedded copy, or the original step if it can't be upgraded.
        """
        if step.is_embedded or self._preset_mgr is None:
            return step
        preset = self._preset_mgr.get_preset(step.preset_name)
        if preset is None:
            return step
        upgraded = SequenceStep.from_preset(
            step.preset_name,
            preset,
            repeat=step.repeat,
            delay_s=step.delay_s,
        )
        if step.channels_override is not None:
            upgraded.channels = list(step.channels_override)
        if step.mode_override is not None:
            upgraded.electrode_config_mode = step.mode_override
        return upgraded

    # -- reorder / remove --------------------------------------------------

    def _move_widget(self, widget: SequenceStepWidget, delta: int) -> None:
        """Move a block by ``delta`` positions, clamped to the ends."""
        widgets = self._step_widgets()
        if widget not in widgets:
            return
        i = widgets.index(widget)
        j = i + delta
        if j < 0 or j >= len(widgets):
            return
        self._steps_layout.removeWidget(widget)
        # Account for the trailing stretch at the end of the layout.
        self._steps_layout.insertWidget(j, widget)
        self._renumber()

    @pyqtSlot(object)
    def _on_move_up(self, widget: SequenceStepWidget) -> None:
        """Move a block one position earlier."""
        self._move_widget(widget, -1)

    @pyqtSlot(object)
    def _on_move_down(self, widget: SequenceStepWidget) -> None:
        """Move a block one position later."""
        self._move_widget(widget, +1)

    @pyqtSlot(object)
    def _on_remove(self, widget: SequenceStepWidget) -> None:
        """Remove a block from the stack."""
        self._steps_layout.removeWidget(widget)
        widget.deleteLater()
        self._renumber()

    # -- add ---------------------------------------------------------------

    @pyqtSlot()
    def _on_add_step(self) -> None:
        """Prompt for a preset and append it as a new step."""
        if self._preset_mgr is None:
            QMessageBox.information(
                self,
                "No Presets",
                "No preset store is loaded yet.",
            )
            return
        names = self._preset_mgr.list_presets()
        if not names:
            QMessageBox.information(
                self,
                "No Presets",
                "Save or import a preset before building a sequence.",
            )
            return
        key, ok = QInputDialog.getItem(
            self,
            "Add Step",
            "Preset:",
            names,
            0,
            False,
        )
        if not ok or not key:
            return
        preset = self._preset_mgr.get_preset(key)
        if preset is None:
            QMessageBox.warning(
                self, "Unknown Preset", f"Preset {key!r} not found."
            )
            return
        # Seed a self-contained step: it copies the preset's values and is
        # independent from here on (the sequence carries the values).
        self.add_step(SequenceStep.from_preset(key, preset))

    # -- persistence -------------------------------------------------------

    @pyqtSlot()
    def _on_save_sequence(self) -> None:
        """Save the current sequence to a chosen ``*.mux16seq`` file."""
        problem = self.step_problem()
        if problem:
            QMessageBox.warning(self, "Sequence Not Saved", problem)
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save sequence",
            "",
            _SEQUENCE_FILE_FILTER,
        )
        if not path:
            return
        if not path.endswith(_SEQUENCE_FILE_SUFFIX):
            path += _SEQUENCE_FILE_SUFFIX
        try:
            self.build_sequence().save_to_path(path)
        except OSError as exc:
            logger.warning("Could not save sequence %s: %s", path, exc)
            QMessageBox.warning(
                self, "Save Failed", f"Could not save sequence: {exc}"
            )
            return
        logger.info("Saved sequence to %s", path)

    @pyqtSlot()
    def _on_load_sequence(self) -> None:
        """Load a ``*.mux16seq`` file into the list."""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Load sequence",
            "",
            _SEQUENCE_FILE_FILTER,
        )
        if not path:
            return
        try:
            # A step that names an electrode setup takes its wiring from
            # the same store as the Setup row; a missing setup fails here.
            sequence = Sequence.load_from_path(
                path,
                self._preset_mgr.electrode_setups
                if self._preset_mgr is not None
                else None,
            )
        except (OSError, ValueError) as exc:
            logger.warning("Could not load sequence %s: %s", path, exc)
            QMessageBox.warning(
                self, "Load Failed", f"Could not load sequence: {exc}"
            )
            return
        self.load_sequence(sequence)
        logger.info("Loaded sequence from %s", path)

    # -- run / stop --------------------------------------------------------

    def _start_refused(self) -> bool:
        """Say why a sequence cannot start now; return False when it can."""
        # Another driver (an MCP client) may hold the instrument even with
        # the engine idle, for example while the person swaps the cell.
        refusal = self._start_guard() if self._start_guard is not None else None
        if refusal:
            QMessageBox.warning(self, "Instrument In Use", refusal)
            return True
        # Refuse a busy engine BEFORE emitting sequence_started: the main
        # window reacts to that signal by resetting the plot tabs and
        # locking the single-run controls, so letting the runner discover
        # the busy engine afterwards would destroy the in-flight run's
        # live plot and then re-enable Start while it is still running.
        if hasattr(self._engine, "isRunning") and self._engine.isRunning():
            QMessageBox.warning(
                self,
                "Engine Busy",
                "A measurement is already running. Stop it before "
                "starting a sequence.",
            )
            return True
        if (
            self._connection_provider is not None
            and self._connection_provider() is None
        ):
            QMessageBox.warning(
                self,
                "Not Connected",
                "No active connection. Connect to the device first.",
            )
            return True
        return False

    @pyqtSlot()
    def _on_run(self) -> None:
        """Build a SequenceRunner and start the current sequence."""
        if self._runner is not None:
            return
        if self._preset_mgr is None or self._engine is None:
            QMessageBox.warning(
                self,
                "Not Ready",
                "Sequencer is not wired to a preset store and engine.",
            )
            return
        if self._start_refused():
            return
        sequence = self.build_sequence()
        if not sequence.steps:
            QMessageBox.information(
                self, "Empty Sequence", "Add at least one step first."
            )
            return
        problem = self.step_problem()
        if problem:
            self._refuse_sequence(problem)
            return
        try:
            questions = (
                ("Mains Noise Not Cancelled", self.mains_notices()),
                ("Samples Will Be Left Out", self.left_over_notices()),
            )
        except (TypeError, ValueError) as exc:
            self._refuse_sequence(exc)
            return
        for title, notices in questions:
            if not notices:
                continue
            more = len(notices) - _MAX_STEPS_NAMED
            if more > 0:
                notices[_MAX_STEPS_NAMED:] = [f"... and {more} more step(s)."]
            reply = QMessageBox.question(
                self,
                title,
                "\n\n".join([*notices, "Start anyway?"]),
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            # An agent can take the instrument, start a run or disconnect
            # while the question is open.
            if (
                reply != QMessageBox.StandardButton.Yes
                or self._start_refused()
            ):
                return

        connection = (
            self._connection_provider()
            if self._connection_provider is not None
            else None
        )
        # Auto-save policy lives outside the panel: the provider returns
        # (base_dir, auto_save_all). Auto-save is fully opt-in — with
        # auto_save_all False, nothing auto-saves.
        base_export_dir, auto_save_all = (
            self._export_base_provider()
            if self._export_base_provider is not None
            else (None, False)
        )

        mains_hz = self._mains_provider()
        try:
            runner = SequenceRunner.from_sequence(
                self._engine,
                connection,
                sequence,
                self._preset_mgr,
                base_export_dir=base_export_dir,
                auto_save_all=auto_save_all,
                parent=self,
                mains_hz=mains_hz,
            )
        except (KeyError, ValueError) as exc:
            self._refuse_sequence(exc)
            return

        runner.sequence_progress.connect(self._on_progress)
        runner.sequence_finished.connect(self._on_finished)
        runner.sequence_error.connect(self._on_error)
        self._runner = runner

        self._update_buttons(running=True)
        self._mains_line = self.mains_changes(sequence, mains_hz)
        if self._mains_line:
            logger.info("Sequence: %s", self._mains_line)
        self._on_progress(0, runner.total_steps)
        self.sequence_started.emit()
        runner.start()

    def _refuse_sequence(self, reason: object) -> None:
        """Say why the sequence cannot be started."""
        QMessageBox.warning(
            self,
            "Invalid Sequence",
            f"Cannot start the sequence: {reason}",
        )

    @pyqtSlot()
    def _on_stop(self) -> None:
        """Abort the running sequence and the in-flight engine step."""
        if self._runner is None:
            return
        self._runner.stop()
        # The runner owns no serial I/O; abort the in-flight engine step
        # so the current measurement actually stops.
        engine = self._engine
        if engine is not None and hasattr(engine, "abort"):
            try:
                engine.abort()
            except Exception as exc:  # noqa: BLE001 - best-effort stop
                logger.warning("Engine abort during stop failed: %s", exc)
        self._teardown_runner()
        self._progress_label.setText("Stopped")

    # -- runner signal handlers -------------------------------------------

    @pyqtSlot(int, int)
    def _on_progress(self, completed: int, total: int) -> None:
        """Update the progress label as each step completes."""
        self._progress_label.setText(
            f"Step {completed} of {total}. {self._mains_line}"
            if self._mains_line
            else f"Step {completed} of {total}"
        )

    @pyqtSlot()
    def _on_finished(self) -> None:
        """Restore controls when the sequence completes.

        Teardown emits ``sequence_stopped`` — the single terminal hook
        where the main window restores controls and offers to save any
        retained step data (same as the stop and error paths).
        """
        self._teardown_runner()
        self._progress_label.setText("Complete")

    @pyqtSlot(str)
    def _on_error(self, message: str) -> None:
        """Restore controls and surface a sequence error."""
        self._teardown_runner()
        self._progress_label.setText(f"Error: {message}")
        QMessageBox.critical(self, "Sequence Error", message)

    # -- internal ----------------------------------------------------------

    def _teardown_runner(self) -> None:
        """Drop the finished runner and re-enable the controls."""
        runner = self._runner
        self._runner = None
        if runner is not None:
            runner.deleteLater()
        self._update_buttons(running=False)
        self.sequence_stopped.emit()

    def _update_buttons(self, running: bool) -> None:
        """Toggle which controls are enabled based on run state."""
        self._run_btn.setEnabled(not running)
        self._stop_btn.setEnabled(running)
        self._add_btn.setEnabled(not running)
        self._save_btn.setEnabled(not running)
        self._load_btn.setEnabled(not running)
        # Lock every step editor while the sequence runs.
        for w in self._step_widgets():
            w.set_controls_enabled(not running)
