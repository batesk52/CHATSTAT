# Lessons Learned

Patterns captured from mistakes, corrections, and failed validations. Agents review this at session start.

## Format

Each lesson follows this pattern:
- **Date:** When it happened
- **Mistake:** What went wrong
- **Root Cause:** Why it happened
- **Rule:** How to prevent it (imperative, actionable)

## Lessons

- **Date:** 2026-12-28
  **Mistake:** The noise check called CVs clean that had a wave of 20 to 130 nA in them, plain to see on the plot. Its ripple index read 0.0.
  **Root Cause:** The index takes a short running median off and looks at what is left, so it sees scatter from point to point only. 60 Hz sampled every 48 ms is a wave of 24 points and went into the "trend". The note did say that a clean reading is no guarantee, but the verdict field said "clean", and the field is what gets read.
  **Rule:** For a known disturbance in sampled data, work out where sampling puts it from the real point time (not the nominal one) and look there. Try a noise check on saved files a person has called noisy, and at made-up frequencies in many files for false alarms, not on made-up curves only. When a check cannot see something, the verdict must say so, not only the note.
- **Date:** 2026-12-29
  **Mistake:** The CV got the measuring share, which rests on a factor measured on another technique, one day after CA had moved to sampling and averaging to be free of that factor. The user had to point it out.
  **Root Cause:** The option was the nearest existing one, so it was extended without asking why CA had been given a second one.
  **Rule:** Before a setting is carried to another technique, read why the last one was added. When two ways exist, offer the one that needs no measured constant, and name the constant if there is one.

- **Date:** 2026-12-23
  **Mistake:** The run after a cut-off fast read began with 107 points of the cut-off run (3,107 points instead of 3,000). `send_script` cleared the receive buffer once, 0.3 s after the abort command.
  **Root Cause:** The cut-off run had ended with the receive buffer full and the instrument held by flow control, with more lines waiting in it. Nothing reads after an abort, so the link stayed like that until the next start. A purge makes room, the instrument sends again, and what it held arrives after the purge. One purge after a fixed wait clears what has arrived, not what is still to come.
  **Rule:** To clear a serial link that uses flow control, purge and then read and discard until nothing has come for a quiet period, with an upper limit, and log what came after the purge. A point count above `t_run / t_interval` means lines from somewhere else: compare the two after a run. Give a port double the state a failed run leaves behind (full buffer, lines held back), not only a clean start.

- **Date:** 2026-12-23
  **Mistake:** Replacing the live plot's private point lists broke `examples/smoke/smoke_main_window.py` and `scripts/paper_screenshots.py`, which read them. The search for users of the lists had covered `src/` and `tests/` only, and the full test run passed; the smoke scripts, run last, showed it.
  **Root Cause:** Scripts outside `src/` and `tests/` reach into private attributes, and the search stopped at the folders the test suite covers.
  **Rule:** Before removing or renaming an attribute, search the whole repository (`examples/`, `scripts/` and `docs/` too). Give outside scripts a public method in place of a private field (`LivePlotWidget.point_counts()`). Run the smoke scripts before the first "the suite is green", not after it. The smoke scripts read the person's settings file: while a window is in use on the computer, run them with `app_settings._DEFAULT_SETTINGS_FILE` pointed at an empty temporary file, so a second window does not try the MCP port of the first.

- **Date:** 2026-12-23
  **Mistake:** Fast chronoamperometry fell behind the instrument. One channel at `t_interval` 0.005 s for 60 s (12,000 points) took 442 s to arrive, and 0.02 s for 300 s took 732 s; both had gaps in the data (status "timing not met"). Runs of 15 s, and every run at 0.1 s, kept time, so all earlier checks had passed. A first fix then still repainted the plot up to four times for one data update, and the repaint count test (20 updates in a loop, a few thousand points) did not show it.
  **Root Cause:** Two costs no test measured. The reader used `Serial.readline` (one driver read per byte) and set the port's timeout before and after every line (two port reconfigurations): about 5 ms a line, the whole sample interval. The live plot redrew every point of the curve every 33 ms on the GUI thread; a redraw holds the interpreter, so the reader stood still for a time that grew with the run (80 ms at the start, 500 ms between 15,000 and 30,000 points). Once the reader was about 2,240 lines behind, the receive buffer was full and flow control stopped the instrument. Every test fed the engine a list of strings and drew a few hundred points. The extra repaints came from pyqtgraph taking the auto-range from the reduced curve, which only happens when many points share a pixel column.
  **Rule:** Work done per point or per redraw must cost the same at the end of a run as at its start: test it at the point count of the longest run people make (60,000), not at 100. A path that must keep up with the instrument gets a test against a source that keeps its own clock and counts what the reader costs (`tests/comms/fake_pico_port.py`), with repaints as slow as on a real screen (an offscreen repaint is many times cheaper). Read the port in blocks, and never assign `Serial.timeout` per line. After changing how the plot draws, trace one live run (data updates against repaints) at the largest point count before trusting a counter in a loop. When a run comes back late, read the status bits before using the data: "timing not met" means the instrument itself was stopped and samples are missing.

- **Date:** 2026-11-23
  **Mistake:** Every check of the range probe ran on a resistor cell, where a pad has no double layer. On a real Pt-black device a multichannel CV overloaded on the first point of every channel after the first, on every range, and the range hint told the agent to stop.
  **Root Cause:** The sweep's `t_eq` wait ran before the MUX loop, so each newly connected pad was stepped from floating to e_begin in the first sample. A resistor cell draws no charging current, so the bench check could not show it.
  **Rule:** Before a run on a real device, rehearse the full procedure on an expendable device of the same kind in the same solution. A resistor cell checks the software path only. Any hold or wait in a multichannel script belongs inside the per-channel body, after the MUX select.

- **Date:** 2026-11-23
  **Mistake:** A fix for 'analyze_cv cannot choose a cycle' first split the loaded record into cycles. The loader had already returned ONE cycle per channel (the last), so the split found one cycle in every real file; the tests built on plain arrays passed.
  **Root Cause:** The fix assumed what the data looked like after loading instead of printing it, and the first tests did not go through the exporter and the loader.
  **Rule:** Before fixing an analysis path, load a real export through the same loader and print what arrives (rows, columns, which curve). Test analysis fixes on files written by the real exporter.

- **Date:** 2026-07-28
  **Mistake:** A clean install from `requirements.txt` pulled PyQt6 6.11.1, and every Qt import failed with `DLL load failed ... The specified procedure could not be found`. It looked like a broken application, not a broken wheel. `Qt6Core.dll` in that release imports `icuuc.dll`, but the `PyQt6-Qt6` wheel ships no ICU; with Anaconda on `PATH` the loader found conda's `icuuc.dll`, whose symbols are version-suffixed (for example `ucnv_open_77`) and do not satisfy Qt's imports.
  **Root Cause:** The dependency had a lower bound only (`PyQt6>=6.5`). A long-lived environment kept working on older versions, so the breakage stayed invisible until someone provisioned from scratch. The test suite could not catch it, because a failed Qt import stops collection before any test runs.
  **Rule:** Cap a dependency at the last version known to work whenever a newer release is known to break, and write the failure mode in a comment beside the pin (`PyQt6<6.11` in `requirements.txt`). Before calling the tree healthy, build a fresh environment from `requirements.txt` or `requirements-lock.txt` and run both the test suite and the smoke scripts.

- **Date:** 2026-06-09 (rule adopted when the agent was built)
  **Mistake:** Loading a native extension (numpy, scipy, pandas, matplotlib) for the first time from inside a running asyncio loop in a worker thread can deadlock on Windows while the extension's DLLs load.
  **Root Cause:** A lazy import moves the first DLL load into the agent thread's running event loop, which exposes it to a known Windows DLL-load deadlock with asyncio threads. The exact lock involved was not recorded.
  **Rule:** Import numpy, scipy, pandas, matplotlib (with the Agg backend forced before any pyplot import) and anthropic at module top, before any asyncio loop starts. Never add a lazy import of a native package inside an agent tool handler.

- **Date:** 2026-10-08
  **Mistake:** The current-range parameter `cr` is the one text-valued run parameter, and the script generator pastes it verbatim into MethodSCRIPT lines. A value that carried a line break could inject a second script line, and the agent's tool arguments, preset files and sequence files could all supply such a value.
  **Root Cause:** Nothing between the sources of `cr` (the GUI, preset and sequence files, the agent's tools) and the generator checked its form. The GUI dropdown offers only valid values, which hid the gap.
  **Rule:** Validate every value that is interpolated into MethodSCRIPT at the single point where each run is built: `TechniqueConfig.__post_init__` accepts `cr` only if it matches `_CR_TOKEN_RE` (`^[0-9]+[pnum]?$`, for example `100n`, `2u`, `1m`). Keep the second guard in the serial layer: `send_script` refuses any line that contains a line break. Give each new free-text parameter a test like `tests/data/test_cr_token_validation.py`.

- **Date:** 2026-10-11
  **Mistake:** Asked for the resistance of all sixteen channels of the vendor resistor test cell, the agent measured in the default wiring, saw current on one channel only, and stopped to ask the user how the cell was wired. It never tried the manual mode, and it wrote that a channel cannot be both the working electrode and the RE/CE.
  **Root Cause:** The system prompt named the three RE/CE modes without saying what each one routes, and the tool schema told the agent to leave the mode alone unless the user named one. The agent had no way to know that the board has two independent multiplexers, or that one conducting channel at position 15 or 16 is the signature of a per-channel RE/CE cell.
  **Rule:** Describe hardware routing to the agent in physical terms (which position each mode holds), and pair every default with the observable pattern that shows the default is wrong and the next step to take. Never write "omit unless the user specifies" for a setting the agent can verify by measurement.

- **Date:** 2026-10-11
  **Mistake:** With the wiring guidance fixed, five headless goal runs still failed: each stopped at the 40 tool-call limit before answering. A second problem hid behind it: the scorer gave zero to a correct answer, because the agent reported sixteen values in a table with the unit in the header and the scorer wanted a unit beside every number.
  **Root Cause:** A multichannel CA result carried point counts only, so reading a plain steady current cost one export plus one analysis call per channel. The cost stayed invisible in the window, which has no call limit, and showed only under the suite's cap. The scorer had been written against hand-made example sentences, not against what the agent really writes.
  **Rule:** Put the scalar a user would read off the plot into the run result itself, per channel, so a multichannel answer costs one call. Run a new goal once in the headless runner before trusting a pass seen in the window. Build scorer tests from real agent answers.

- **Date:** 2026-10-11
  **Mistake:** Asked for an impedance spectrum on one channel of a cell with per-channel RE/CE, the agent swept it in the default wiring, where that channel is open. The sweep took 15 minutes. The result's own verdict then said the sweep looked under-ranged and told the agent to re-run at a LARGER current range, and the agent did.
  **Root Cause:** `eis_quality` judged a sweep only by overload and NaN points. An open channel returns noise with NaN and negative Z' but no overload bit, so it matched the under-range signature and got advice in the wrong direction. The wiring check in the prompt also described a multichannel pattern only, which a one-channel run never shows.
  **Rule:** A verdict that proposes a corrective action must first rule out the case where no signal arrived at all: compare the measured current with the range before reading NaN as overload (`no_current`, AC current under 0.5% of the range and no overload bit). Tell the agent to confirm that a channel conducts with a few seconds of CA before any long measurement.

- **Date:** 2026-10-11
  **Mistake:** A goal that named a current range ("start at 1 uA") made the agent skip the short wiring check and start the sweep at once. The sweep ran 15 minutes on an open channel. With the wiring found, the next sweep ran 15 minutes on a range that overloaded on every point. Two such sweeps cannot fit in a 30-minute session, so the goal could not pass even when every decision after the first was right.
  **Root Cause:** The only guard against a sweep that cannot give usable data was a sentence in the system prompt, and a specific instruction from the user outweighed it. The engine ran the whole sweep and judged it only at the end.
  **Rule:** When the first seconds of a long measurement can show that it will fail, check there, in code, and stop. Do not leave it to guidance text. Return the reason and the next step in the tool result. Keep the guard narrow (one channel, pinned range) so it cannot stop a run where only part of the data is bad.

- **Date:** 2026-10-11
  **Mistake:** Two agent sessions reported a resistance of 140 and 261 megaohm for a 1 kOhm resistor. The channel was open in the wiring used and read a steady 2 to 4 nA.
  **Root Cause:** The hold result's own note gave the formula resistance = e_dc / mean_current_a and said a current "within noise of zero" means no current. An open channel's few nA is steady and several times its own spread, so it passed that test and the agent applied the formula it had been handed.
  **Rule:** A result must never offer a formula next to a value that may not be a measurement. Judge "no signal" against the scale of the measurement (the range), not against the noise, put the verdict in a field, and say in the note what not to compute. No value is better than a wrong value.

- **Date:** 2026-10-11
  **Mistake:** The early stop was written from an assumption (an open channel returns noise) and from one resistor cell. On the instrument an open channel returned a steady capacitive signal through about 6 pF of board capacitance, and the code called it a connected cell. A review then showed the same code would stop a healthy capacitive electrode and send it between two ranges without end.
  **Root Cause:** The feature was tested only against the cases its author had in mind. Unit tests encoded the assumption instead of checking it, and the goal suite could not reach the code path because the agent had learned to avoid the open wiring.
  **Rule:** A check that decides from data must be run on the instrument for every verdict it can give before it is trusted, with a script that needs no model (scripts/early_stop_check.py). Have someone who did not write it try cells it was not written for: at least a resistor, a capacitor, and nothing connected.

- **Date:** 2026-11-12
  **Mistake:** After the single wiring model, applying the per-electrode setup, then a two-channel preset at RE/CE 15, then Select All gave the table [15, 15, 3..14, 15, 15], and Start refused it. The same change also wrote setups files that the previous version refused.
  **Root Cause:** The tests applied one setup at a time to a fresh table and checked the file against the new reader only. State left in the rows that were not enabled, and the reader one version back, were never part of a test.
  **Rule:** Test GUI state changes as sequences of real actions (apply, apply, bulk button, Start), not one action on a fresh widget. When a file format changes, test a newly written file against the previous reader's rules, and keep writing the older form wherever it can express the data.

- **Date:** 2026-11-12
  **Mistake:** The agent's setup lookup returned the first setup whose key or display name matched, so a saved setup reusing a built-in's display name made the agent run the built-in's wiring. The same branch also derived the wiring label from `re_ce_channels` for older requests, which refused one older call and relabelled another.
  **Root Cause:** Name lookup was written without asking whether names are unique (saving dedupes by key only), and "make the rules stricter" was treated as compatible with "every older call still works".
  **Rule:** A lookup by a human-chosen name checks for duplicates and refuses ambiguity, and uses one shared function everywhere a name is resolved. When a task says older calls must behave the same, any behaviour change for an older call (refusal or different label) is reverted or put to the owner, and the older-call test lists the exact label too.

- **Date:** 2026-11-12
  **Mistake:** The Select All fix covered only the reported sequence (per-electrode table, then a shared-15 preset). Its mirror (shared table, then a per-electrode preset, then Select All) still gave a table Start refused, and a hand-edited setup listed out of order ran in a different channel order in the agent than in the GUI.
  **Root Cause:** The fix was written for the one sequence in the report, not for the rule behind it (a bulk button must produce a table Start accepts whenever it can infer every RE/CE position from the table, and never one Start accepts with a position nobody chose; narrowed on 2026-11-14, see that lesson), and "same setup, same script" was tested only on built-ins, which are all ascending.
  **Rule:** When fixing a state bug, state the invariant and test the mirror sequence and the non-built-in inputs (hand-edited, out of order) that the docs invite, not only the reported steps.

- **Date:** 2026-11-12
  **Mistake:** The first MCP server refused an outside call while the in-app agent was in a turn, but nothing refused the in-app agent (or a second MCP client) while an MCP call ran, and the refusal was a check in one GUI-thread call followed by the run in another. A review started a measurement from the dock's path while an MCP client's cell-switch banner waited for the person, and showed two clients could abort each other's run or silently replace each other's banner.
  **Root Cause:** "One driver at a time" was built as a guard on the new caller only, from the old caller's busy flag, which a queued signal sets late. The tests checked the direction that was built and never the reverse or two clients of the same kind.
  **Rule:** Mutual exclusion between drivers is one lease, checked and taken in the same step on the thread that owns it, held for the whole operation and released in `finally`, and every driver (both agents, Start, the sequencer) goes through it. Test every pair of drivers in both directions, and two of the same kind, while the first is in its longest wait. Also test a client that dies without saying so (killed process), not only one that exits cleanly.

- **Date:** 2026-11-14
  **Mistake:** Select All was documented as giving "a table Start accepts whenever one exists", but after the per-electrode setup, Select None and Select All it gave CH1-CH16 with CH15 and CH16 as working electrodes, which Start refused. After the per-electrode setup and a two-channel preset at swapped positions, Select All gave CH1-CH14 with CH3-CH14 at positions left from the earlier setup, and Start accepted that wiring although nobody chose it. In the MCP server, an error after the driver lease was taken (not a cancel) left the lease held until restart, and a run the person started with Start was not a driver at all, so an MCP client could stop it with `abort_measurement`.
  **Root Cause:** The rows that are not enabled keep their RE/CE, and the code reused that hidden state as if the person had chosen it; the docstring's claim was wider than what any rule can infer, and no test pressed Select None first. The lease give-back was written for the cancel path only. The list of drivers the lease covers was built from the agent side and left out the person's own single run.
  **Rule:** A bulk action never turns leftover hidden state into a table Start accepts: it uses only values the current table defines, or sets a value Start refuses, and its docstring states exactly which inputs it can complete. Every take of a lease or lock has a release on every exit path (cancel and any other exception), with a test that injects a failure right after the take and then shows the next driver is accepted. When drivers share a lease, list the person's own actions (Start, a sequence, Stop) first and test each against each outside driver.

- **Date:** 2026-11-22
  **Mistake:** The first MCP bench check on the instrument found three gaps no test had caught. `analyze_ecsa` could not use the agent's own data: each `run_cv` records one scan rate and exports its own file, and the tool read one file. A CV result carried no current value, so the client estimated a resistance from two sweep end points. The agent's `connect_device` opened the port while the Connection panel kept saying "Disconnected".
  **Root Cause:** Each tool was tested on its own inputs (a hand-made multi-rate file, a summary without values, the panel after the Connect button), never on what another tool of the same agent actually produces or changes. The ECSA tool was written for files recorded elsewhere, and the connect path skipped the window's own update.
  **Rule:** Test an agent workflow end to end on the outputs of the agent's own tools: run, export, then analyze the exported files, through the real exporter. Every state the agent changes (connection, running, cell switch) must reach the same window widgets the person's own button updates, with a test that changes it through the agent path. Run every new tool path on the instrument before calling it done.

- **Date:** 2026-11-22
  **Mistake:** Tests added to `tests/agent/test_ecsa_files.py` vanished twice, and full runs reported 1036 tests instead of 1041. A one-off helper, `claude_test_files/fix_lsv_test.py`, rewrote that test file when run; its name matches pytest's default `*_test.py` pattern, and `claude_test_files/` is not excluded from collection, so every full run imported it and rolled the file back.
  **Root Cause:** A helper script was named like a test, and the suite collects every folder under the repository root.
  **Rule:** Never name an agent script `test_*.py` or `*_test.py`, in `claude_test_files/` or anywhere outside `tests/`. Put side effects of a one-off script under `if __name__ == "__main__":`. `pytest.ini` now sets `testpaths = tests` so `claude_test_files/` is never collected. After a full run, check `git status` for files the run changed; a test count that does not move after adding tests means something removed them.

- **Date:** 2026-12-29
  **Mistake:** Mains noise cancelling for the CV went out twice as working while its curves were still rippled. The first live runs were called free of hum, and the false steps at range changes were found only afterwards; the second version held the range and still had a ripple of 22 to 49 nA every 34 mV. The person at the bench saw it on the plot before the report did.
  **Root Cause:** Success was judged by the one number the change was made for, the size of the 60 Hz line, and by a noise check that looks only there. The method, averaging fast samples, was carried over from CA, where the potential stands still, to a sweep, where every fast sample follows a new potential step.
  **Rule:** Judge a change of how data are taken on the whole curve: plot it, take a smooth line off, look at everything that is left, and compare its shape with a run without the change, before saying that it works. A method checked on one technique is untested on another. Say "removed the hum" and "gave a clean curve" as two separate results.

- **Date:** 2026-12-29
  **Mistake:** The measuring share of a CV was offered as a field and as an argument of `run_cv`, although mains noise cancelling works it out. An agent's run left 0.386 in the field, which would have stopped the cancelling at the next scan rate. The user asked why the setting was there at all.
  **Root Cause:** The CA field was carried over to the CV without asking what a person would use it for. The value follows from the mains frequency, the step and the scan rate.
  **Rule:** Offer a setting only when a person or an agent has a choice to make with it. A value that follows from other settings is worked out when the run starts, shown in the note, the result and the files, and never offered as a field or an argument.

- **Date:** 2026-12-29
  **Mistake:** Mains noise cancelling was shipped switched off. In a freshly started window the first CV had its ripple back, and nothing said why. The user had asked whether it was really automatic.
  **Root Cause:** The default was chosen to keep every script as it was, not from what a person at the bench expects of a new window. The runs that proved it had all asked for it by name.
  **Rule:** Test a fix the way a person meets it: a new window, no saved settings, nothing said about the feature. If it helps nearly every run and warns where it cannot, make it the default, and store Off as a choice of its own.

- **Date:** 2026-12-29
  **Mistake:** Mains noise cancelling added samples to an alternating CA without asking whether a round of all channels still fits in `t_interval`, and a sequence with a step that has no valid script started and stopped halfway.
  **Root Cause:** The change was checked on one technique and one channel at a time. The settings it adds were never followed to what else depends on them: the number of channels, the time of a round, the steps of a sequence.
  **Rule:** When code changes settings for the person, list everything that is worked out from those settings (time of a run, spacing of the points, other channels, later runs, what the form shows) and test each. Build every script of a queue before the first one starts.

- **Date:** 2026-12-29
  **Mistake:** With a few new tests the agent tests crashed Python (access violation) in a test that had not changed.
  **Root Cause:** A fixture closed its main window but did not delete it. Garbage collection then removed the window's plots in the middle of a later test's event loop. The weakness was there before; the new tests only moved the moment of collection.
  **Rule:** A test fixture that opens a window closes it, calls `deleteLater()` and sends the `DeferredDelete` events. When a crash comes with new tests, force a garbage collection at the crashing line on the old code before blaming the change.
