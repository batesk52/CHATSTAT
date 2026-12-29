"""Reusable per-technique parameter editor (sequencer feature).

This module is the single authority for parameter-editing widgets: the
label/unit table, the current-range and bandwidth option lists, the
spin-step heuristic, and the widget factory/reader. Both the single-run
technique panel (``controls.py``) and each sequence step's embedded
editor build their forms through these helpers, so the two editors
cannot drift (a new combo-backed parameter or range tweak lands in both
at once). ``controls.py`` imports from here — never the reverse.

``ParameterForm`` is the ready-made editable grid used by the sequence
step blocks: seed it with :meth:`set_config`, read back via
:meth:`get_params`.

A form has one row for each default parameter of the technique
(``scripts.technique_params``) and one for each optional parameter
(``scripts.optional_params``: the measuring share of CA and CV and the CA
samples per point). An optional row is a field that may be left empty. Empty, its
key is absent from the parameters that are read back, so the script is
unchanged. ``OPTIONAL_FIELDS`` says how each optional parameter is shown
and checked; a new one needs an entry there and nothing else in the forms.
The measuring share of a CV has a field of its own kind
(``mains_share_edit.MainsShareEdit``), which can also fill the box in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QWidget,
)

from src.gui.mains_share_edit import MainsShareEdit
from src.gui.optional_number_edit import (
    OptionalNumberEdit,
    format_optional_number,
)
from src.techniques.scripts import (
    ACQUISITION_FRAC_KEY,
    CURRENT_RANGES,
    EIS_CURRENT_RANGES,
    EIS_RANGE_MODES,
    RANGE_MODES,
    SAMPLES_PER_POINT_KEY,
    expected_left_over,
    optional_params,
    technique_params,
    validate_acquisition_frac,
    validate_samples_per_point,
)

# Parameter display names and units for field labels.
PARAM_LABELS: dict[str, tuple[str, str]] = {
    "e_begin": ("E begin", "V"),
    "e_end": ("E end", "V"),
    "e_step": ("E step", "V"),
    "e_vertex1": ("E vertex 1", "V"),
    "e_vertex2": ("E vertex 2", "V"),
    "e_pulse": ("E pulse", "V"),
    "e_dc": ("E DC", "V"),
    "e_ac": ("E AC", "V"),
    "e_cond": ("E conditioning", "V"),
    "e_dep": ("E deposition", "V"),
    "e_eq": ("E equilibration", "V"),
    "scan_rate": ("Scan rate", "V/s"),
    "t_pulse": ("t pulse", "s"),
    "t_run": ("t run", "s"),
    "t_interval": ("t interval", "s"),
    "t_base": ("t base", "s"),
    "t_cond": ("t conditioning", "s"),
    "t_dep": ("t deposition", "s"),
    "t_eq": ("t equilibration", "s"),
    "amplitude": ("Amplitude", "V"),
    "frequency": ("Frequency", "Hz"),
    "freq_start": ("Freq start", "Hz"),
    "freq_end": ("Freq end", "Hz"),
    "i_dc": ("I DC", "A"),
    "i_ac": ("I AC", "A"),
    "n_scans": ("# Scans", ""),
    "n_freq": ("# Frequencies", ""),
    "settle_time": ("Settle time", "s"),
    "samples_per_visit": ("Samples per channel visit", ""),
    "cr": ("Current range", ""),
    "bw_hz": ("Max Bandwidth", "Hz"),
    "eis_range_mode": ("Range selection", ""),
    "range_mode": ("Range selection", ""),
    ACQUISITION_FRAC_KEY: ("Measuring share", ""),
    SAMPLES_PER_POINT_KEY: ("Samples per point", ""),
}

# Help text shown when the pointer rests on a parameter's label or field.
# Rich text, so that Qt wraps the lines. The figures for the measuring
# share and for the samples per point are the ones in the run_ca tool
# description (src/agent/tools.py); keep them in step.
PARAM_TOOLTIPS: dict[str, str] = {
    ACQUISITION_FRAC_KEY: (
        "<qt><p>The share of each sampling interval (t interval) in which "
        "the instrument measures: a number greater than 0 and less than "
        "1.</p>"
        "<p>Empty sends nothing, and the instrument uses its default, "
        "0.25.</p>"
        "<p>Mains hum averages out when the instrument measures over "
        "whole mains cycles. Measured on an EmStat Pico on 2026-12-27: "
        "the real measuring time is about 0.893 of the interval times "
        "this share. So for 60 Hz mains at an interval of 0.1 s, 0.373 "
        "gives two whole mains cycles and 0.1866 gives one.</p>"
        "<p>A large share can make the instrument miss its sample "
        "times.</p>"
        "<p>Not measured: a cell with liquid, other intervals, 50 Hz "
        "mains.</p></qt>"
    ),
    SAMPLES_PER_POINT_KEY: (
        "<qt><p>A whole number from 2 up: the instrument takes this many "
        "fast samples for every stored point and their mean is stored. "
        "t interval stays the spacing of the stored points; t interval "
        "divided by this number must be 0.002 s or more. Empty stores "
        "every sample, as before.</p>"
        "<p>With t interval 0.1 s and 50, each point is the mean of "
        "100 ms: a whole number of mains cycles at both 50 Hz and 60 Hz, "
        "so mains pickup averages out. Slow changes of the cell's own "
        "current are not removed.</p>"
        "<p>Measured on an EmStat Pico on 2026-12-27 with a dry "
        "electrode: reads at 500 samples a second, averaged in 100 ms "
        "blocks afterwards, left 0.10 nA of scatter on battery power and "
        "0.33 nA with a laptop charger plugged in, where a default read "
        "left 5 to 12 nA. This setting itself ran on the instrument the "
        "same day with the electrode in liquid: over 40 s the current "
        "moved by 1 to 2 nA where a default read moved by 18 to 21 nA."
        "</p></qt>"
    ),
}

# Help text of a parameter that means something else for one technique.
TECHNIQUE_TOOLTIPS: dict[tuple[str, str], str] = {
    ("cv", ACQUISITION_FRAC_KEY): (
        "<qt><p>The share of each potential step in which the instrument "
        "measures: a number greater than 0 and less than 1.</p>"
        "<p>Empty sends nothing, and the instrument uses its default, "
        "0.25.</p>"
        "<p>Mains hum shows in a CV as a slow wave, a few turns a second. "
        "It averages out when the instrument measures over whole mains "
        "cycles in every step. The Mains button in the field works that "
        "share out for the E step and scan rate set here; use it again "
        "after changing either. An amber border means that the share "
        "covers no whole number of cycles.</p>"
        "<p>Every point is then measured for longer and from earlier in "
        "its step, so more of the charging current is in it. Compare peak "
        "currents, charges and capacitances only between CVs with the same "
        "share.</p>"
        "<p>Not measured on the instrument with a CV yet: the arithmetic "
        "comes from chronoamperometry.</p></qt>"
    ),
}


def param_tooltip(name: str, technique: str | None = None) -> str:
    """Help text of a parameter on a technique's form (may be empty)."""
    return TECHNIQUE_TOOLTIPS.get(
        ((technique or "").lower(), name), PARAM_TOOLTIPS.get(name, "")
    )


# Grey text an optional field shows while it is empty.
PARAM_PLACEHOLDERS: dict[str, str] = {
    ACQUISITION_FRAC_KEY: "instrument default (0.25)",
    SAMPLES_PER_POINT_KEY: "off: every sample is stored",
}

# Current range options for the combo box. BOTH ladders now live in
# src.techniques.scripts (the owner of mode/range knowledge) and are
# re-exported here under their historical names, so the GUI dropdown, the
# agent tool schema and the agent auto-range summaries share one definition
# and the agent layer never has to import a GUI module to learn the ladder.
#
# EIS runs the potentiostat in HIGH-SPEED mode 3, which exposes a DIFFERENT
# current-range ladder. Offering the mode-2 list for EIS is a footgun: ranges
# like 2u/63u are invalid in mode 3 and the device returns no data, while valid
# ranges (50u/200u) are absent. The mode-3 ladder lives in src.techniques.scripts
# (the owner of mode/range knowledge) and is imported here so the GUI dropdown,
# the agent tool schema, and the agent auto-range summary share one definition.
# GEIS shared this branch until 2026-07-28; it was retired from the GUI and
# agent surfaces, and the only caller below never sees a mode-3 technique
# other than EIS.


def current_ranges_for(technique: str | None) -> list[str]:
    """Current-range options valid for ``technique``'s pgstat mode.

    EIS uses the high-speed (mode-3) ladder; everything else uses the
    low-speed (mode-2) ladder.
    """
    if (technique or "").lower() == "eis":
        return EIS_CURRENT_RANGES
    return CURRENT_RANGES

# Max bandwidth options for combo box (Hz).
# Mode-2 sweep range; default 400 preserves legacy behavior.
BANDWIDTH_HZ = [0.4, 4, 40, 400, 4000, 40000, 200000]


def guess_step(value: float) -> float:
    """Guess a reasonable spin box step size from a default value.

    Args:
        value: The default parameter value.

    Returns:
        A step size (order-of-magnitude smaller than the value).
    """
    if value == 0:
        return 0.001
    abs_val = abs(value)
    if abs_val >= 100:
        return 1.0
    if abs_val >= 1:
        return 0.1
    if abs_val >= 0.01:
        return 0.001
    if abs_val >= 0.0001:
        return 0.00001
    return abs_val / 10.0


def _share_problem(value: Any, _refusal: str) -> str:
    """The form's sentence for a measuring share that cannot be used."""
    return (
        f"{PARAM_LABELS[ACQUISITION_FRAC_KEY][0]} must be a number greater "
        f"than 0 and less than 1, for example 0.373; got {value!r}. Leave "
        "the field empty for the instrument's default, 0.25."
    )


def _samples_problem(_value: Any, refusal: str) -> str:
    """The form's sentence for samples per point that cannot be used.

    The rule has several refusals, each with its own numbers (not a whole
    number of 2 or more, too fast for the t interval, does not divide it),
    so its own sentence is kept, with the names the form shows.
    """
    shown = refusal.replace(
        SAMPLES_PER_POINT_KEY, PARAM_LABELS[SAMPLES_PER_POINT_KEY][0]
    ).replace("t_interval", PARAM_LABELS["t_interval"][0])
    return f"{shown} Leave the field empty to store every sample."


@dataclass(frozen=True)
class OptionalField:
    """How the forms show and check one optional parameter.

    Attributes:
        validate: The rule in ``scripts`` every run is checked with again
            when its ``TechniqueConfig`` is built: called with the
            technique and a parameter dict, it raises ``ValueError`` for a
            value that cannot be used.
        problem: Turns that refusal into the form's sentence; called with
            the value and the rule's message.
        integer: True for a whole number (see ``OptionalNumberEdit``).
        reads: Other parameters of the same form that the rule reads.
            The field's red border follows them too.
    """

    validate: Callable[[str, Any], Any]
    problem: Callable[[Any, str], str]
    integer: bool = False
    reads: tuple[str, ...] = ()


# One entry for every name ``scripts.optional_params`` can return.
OPTIONAL_FIELDS: dict[str, OptionalField] = {
    ACQUISITION_FRAC_KEY: OptionalField(
        validate=validate_acquisition_frac, problem=_share_problem
    ),
    SAMPLES_PER_POINT_KEY: OptionalField(
        validate=validate_samples_per_point,
        problem=_samples_problem,
        integer=True,
        reads=("t_interval",),
    ),
}


def optional_param_problem(
    technique: str, params: Mapping[str, Any]
) -> Optional[str]:
    """Say what is wrong with an optional parameter, in the form's words.

    The window calls this before it starts a run, saves a preset, or runs
    or saves a sequence, so a value that cannot be used is refused there
    with the name the person sees on the form. The rule itself is the one
    in ``scripts`` (``OPTIONAL_FIELDS[name].validate``), which every run
    is checked with again when its ``TechniqueConfig`` is built.

    Args:
        technique: Technique identifier (any case).
        params: The parameters read from a form, a preset or a step.

    Returns:
        One or two sentences about the first optional parameter that is
        wrong, or ``None`` when none of this technique is. A technique
        without the parameter gives ``None`` here; a key it does not
        accept is refused where the run is built, as before.
    """
    for name in optional_params(technique):
        if name not in params:
            continue
        field = OPTIONAL_FIELDS[name]
        checked = {
            key: params[key] for key in (name, *field.reads) if key in params
        }
        try:
            field.validate(technique, checked)
        except ValueError as exc:
            return field.problem(params[name], str(exc))
    return None


def left_over_notice(
    technique: str, params: Mapping[str, Any]
) -> Optional[str]:
    """Say, before a run, that its last samples will not fill a point.

    With samples per point, a t run that is not a whole number of
    t intervals ends inside a point. Those samples are measured but not
    stored. The window says so before it starts such a run or a sequence
    with one; the run itself is allowed.

    Args:
        technique: Technique identifier (any case).
        params: Parameters that :func:`optional_param_problem` accepts.

    Returns:
        Two sentences with the numbers, or ``None`` when every sample
        will be stored or the run averages nothing.
    """
    if SAMPLES_PER_POINT_KEY not in optional_params(technique):
        return None  # refused where the run is built
    expected = expected_left_over(technique, dict(params))
    if expected is None or not expected[1]:
        return None
    points, left_over = expected
    values = {**technique_params(technique), **params}
    t_run = format_optional_number(values["t_run"])
    t_interval = format_optional_number(values["t_interval"])
    return (
        f"{PARAM_LABELS['t_run'][0]} {t_run} s does not divide "
        f"into {PARAM_LABELS['t_interval'][0]}s of {t_interval} s: "
        f"about {left_over} sample(s) at the end will not fill a point of "
        f"{values[SAMPLES_PER_POINT_KEY]} samples and will be left out. "
        f"Each channel will store {points} point(s)."
    )


def form_rows(
    technique: str, values: Optional[Mapping[str, Any]] = None
) -> list[tuple[str, Any]]:
    """Return the rows of a technique's form, in order, as (name, value).

    One row for each default parameter, then one for each optional
    parameter. A value in ``values`` wins over the default. An optional
    parameter that ``values`` does not give has the value ``None``, which
    is an empty field.

    Args:
        technique: Technique identifier.
        values: Values to show (a subset is fine).

    Raises:
        ValueError: If the technique is not supported.
    """
    values = values or {}
    rows = [
        (name, values[name] if name in values else default)
        for name, default in technique_params(technique).items()
    ]
    rows += [(name, values.get(name)) for name in optional_params(technique)]
    return rows


def make_param_label(name: str, technique: str | None = None) -> QLabel:
    """Create the label of a parameter row (name, unit and help text)."""
    label_text, unit = PARAM_LABELS.get(name, (name, ""))
    label = QLabel(f"{label_text} ({unit})" if unit else label_text)
    label.setToolTip(param_tooltip(name, technique))
    return label


def _when_changed(widget: QWidget, slot: Callable[[], None]) -> None:
    """Call *slot* whenever the value of a parameter widget changes."""
    if isinstance(widget, (QDoubleSpinBox, QSpinBox)):
        widget.valueChanged.connect(slot)
    elif isinstance(widget, QComboBox):
        widget.currentIndexChanged.connect(slot)
    elif isinstance(widget, QLineEdit):
        widget.textChanged.connect(slot)


def _create_optional_widget(
    name: str,
    default: Any,
    on_change,
    technique: str | None,
    siblings: Optional[Mapping[str, QWidget]],
) -> OptionalNumberEdit:
    """Create the field of an optional parameter (see ``OPTIONAL_FIELDS``).

    The red border follows the same rule as the refusal at Start. A rule
    that reads other parameters gets them from ``siblings``, the form's
    own widgets, and the border is set again when one of them changes.
    """
    field = OPTIONAL_FIELDS[name]
    others = siblings if siblings is not None else {}

    def check(value: Any) -> Optional[str]:
        params = {name: value}
        for other in field.reads:
            if other in others:
                params[other] = read_param_widget(other, others[other])
        return optional_param_problem(technique or "", params)

    reads = field.reads
    if name == ACQUISITION_FRAC_KEY and (technique or "").lower() == "cv":
        # The share that suits the mains follows from these two.
        reads = (*reads, "e_step", "scan_rate")
        edit: OptionalNumberEdit = MainsShareEdit(
            cv_params=lambda: {
                other: read_param_widget(other, others[other])
                for other in ("e_step", "scan_rate")
                if other in others
            },
            check=check,
        )
        edit.set_help(param_tooltip(name, technique))
    else:
        edit = OptionalNumberEdit(check=check, integer=field.integer)
        edit.setToolTip(param_tooltip(name, technique))
    edit.setPlaceholderText(PARAM_PLACEHOLDERS.get(name, ""))
    edit.set_value(default)
    edit.textChanged.connect(lambda: on_change())
    for other in reads:
        if other in others:
            _when_changed(others[other], edit.refresh)
    return edit


def create_param_widget(
    name: str,
    default: Any,
    on_change,
    technique: str | None = None,
    siblings: Optional[Mapping[str, QWidget]] = None,
) -> QWidget:
    """Create the appropriate input widget for a single parameter.

    Mirrors ``TechniquePanel._create_param_widget`` but takes an explicit
    ``on_change`` callback so it is reusable outside that class.

    Args:
        name: Parameter name (drives special-cased widgets like ``cr``).
        default: Seed value.
        on_change: Zero-arg callable fired whenever the value changes.
        technique: Technique key, used to pick the valid current-range
            ladder for the ``cr`` combo (EIS uses mode-3 ranges).
        siblings: The form's widgets made so far, by parameter name. An
            optional field whose rule reads another parameter (the
            samples per point read the t interval) looks it up here; the
            rows of the default parameters come first, so it is there.

    Returns:
        A ``QComboBox`` (``cr`` / ``bw_hz`` / the range modes),
        ``QSpinBox`` (int), ``QDoubleSpinBox`` (float) or, for an optional
        parameter, an ``OptionalNumberEdit`` (empty when ``default`` is
        ``None``).
    """
    if name in OPTIONAL_FIELDS:
        return _create_optional_widget(
            name, default, on_change, technique, siblings
        )

    if name == "cr":
        combo = QComboBox()
        for cr in current_ranges_for(technique):
            combo.addItem(cr)
        idx = combo.findText(str(default))
        if idx >= 0:
            combo.setCurrentIndex(idx)
        combo.currentIndexChanged.connect(lambda: on_change())
        return combo

    if name in ("eis_range_mode", "range_mode"):
        combo = QComboBox()
        modes = EIS_RANGE_MODES if name == "eis_range_mode" else RANGE_MODES
        for mode in modes:
            combo.addItem(mode)
        idx = combo.findText(str(default))
        if idx >= 0:
            combo.setCurrentIndex(idx)
        combo.currentIndexChanged.connect(lambda: on_change())
        return combo

    if name == "bw_hz":
        combo = QComboBox()
        for hz in BANDWIDTH_HZ:
            label = str(int(hz)) if float(hz).is_integer() else str(hz)
            combo.addItem(label, hz)
        try:
            default_hz = float(default)
        except (TypeError, ValueError):
            default_hz = 400.0
        idx = combo.findText(
            str(int(default_hz))
            if default_hz.is_integer()
            else str(default_hz)
        )
        if idx >= 0:
            combo.setCurrentIndex(idx)
        combo.currentIndexChanged.connect(lambda: on_change())
        return combo

    if isinstance(default, int):
        spin = QSpinBox()
        spin.setRange(0, 10000)
        spin.setValue(default)
        spin.valueChanged.connect(lambda: on_change())
        return spin

    spin = QDoubleSpinBox()
    spin.setDecimals(6)
    spin.setRange(-10.0, 1e8)
    spin.setSingleStep(guess_step(default))
    spin.setValue(float(default))
    spin.valueChanged.connect(lambda: on_change())
    return spin


def read_param_widget(name: str, widget: QWidget) -> Any:
    """Read one parameter widget's current value (inverse of create).

    An optional field gives ``None`` when it is empty, the number when it
    holds one, and the typed text otherwise (see ``OptionalNumberEdit``).
    """
    if isinstance(widget, OptionalNumberEdit):
        return widget.value()
    if isinstance(widget, QDoubleSpinBox):
        return widget.value()
    if isinstance(widget, QSpinBox):
        return widget.value()
    if isinstance(widget, QComboBox):
        if name == "bw_hz":
            data = widget.currentData()
            if data is None:
                try:
                    data = float(widget.currentText())
                except (TypeError, ValueError):
                    data = 400
            return data
        return widget.currentText()
    return None


def read_param_widgets(widgets: Mapping[str, QWidget]) -> dict[str, Any]:
    """Read a form's widgets into a parameter dict.

    One entry for each field, except that an optional field left empty
    gives no entry at all: for such a parameter a missing key is the
    setting "not set", and the script is then unchanged. A value that
    cannot be used is not dropped: it is returned as typed and refused
    where the run or the file is built (see :func:`optional_param_problem`).

    Args:
        widgets: Parameter name to widget, in row order.

    Returns:
        The parameter dict of the form.
    """
    params: dict[str, Any] = {}
    for name, widget in widgets.items():
        value = read_param_widget(name, widget)
        if value is None and isinstance(widget, OptionalNumberEdit):
            continue
        params[name] = value
    return params


class ParameterForm(QWidget):
    """An editable grid of a technique's parameters.

    Build it, call :meth:`set_config` with a technique + seed values, edit
    in the GUI, and read the result back with :meth:`get_params`.

    Signals:
        params_changed(): Emitted whenever any field changes.
    """

    params_changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._technique: str = ""
        self._widgets: dict[str, QWidget] = {}
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)

    def set_config(self, technique: str, params: dict[str, Any]) -> None:
        """Rebuild the form for ``technique`` and seed it with ``params``.

        Every parameter the technique defines gets a row (so the user sees
        the full set), with the seed value applied where supplied. An
        optional parameter gets a row too; it is empty unless ``params``
        gives a value.

        Args:
            technique: Technique identifier.
            params: Values to pre-fill (a subset is fine).
        """
        self._technique = technique.lower()
        self._widgets.clear()
        while self._grid.count():
            item = self._grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        try:
            # Defaults seeded with the supplied values (supplied wins).
            rows = form_rows(self._technique, params)
        except ValueError:
            return

        for row, (name, value) in enumerate(rows):
            self._grid.addWidget(
                make_param_label(name, self._technique), row, 0
            )
            widget = create_param_widget(
                name,
                value,
                self.params_changed.emit,
                self._technique,
                self._widgets,
            )
            self._grid.addWidget(widget, row, 1)
            self._widgets[name] = widget

    def get_params(self) -> dict[str, Any]:
        """Return the current values as a parameter dict.

        An optional field left empty gives no key (see
        :func:`read_param_widgets`).
        """
        return read_param_widgets(self._widgets)

    @property
    def technique(self) -> str:
        """The technique this form is currently configured for."""
        return self._technique
