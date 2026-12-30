# Project Conventions

Template: codebase

ChatStat is a PyQt6 desktop application for the PalmSens EmStat Pico on its MUX16 multiplexer board, with an embedded language-model agent. `README.md` is the public user guide, not a blueprint; track work in `action_log.md`.

## Ground Rules

- **This repository is public.** No internal project IDs, names of people, sample or chip IDs, or plans in any tracked file: code, comments, tests, docs and these core files.
- **No emojis** anywhere (source, logs, prints, Markdown). The Windows console uses cp1252.
- **Eager native imports.** Import numpy, scipy, pandas, matplotlib (Agg backend) and anthropic at module top, before any asyncio loop starts. A first import of a native extension inside a running loop can deadlock on Windows while its DLLs load.
- **Vendored analysis is read-only.** `src/vendor/electrochem_analysis/` is a copy of a separate analysis library; its package docstring records the source and the copy. Never edit it in place: fix the library, then copy it again.
- **Tests** live in `tests/`, mirror `src/`, and need no instrument and no API key: `QT_QPA_PLATFORM=offscreen python -m pytest -q`.
- **Agent scripts** (one-off checks, validation, debugging) go in `claude_test_files/`, which is gitignored. Move anything worth keeping into `tests/` or `examples/smoke/`. The smoke scripts in `examples/smoke/` must keep printing `SMOKE PASS`.
- **Settings folder:** `~/.emstat_pico_mux16/` holds `presets.mux16` and `app_settings.json` (which includes the agent API key in plain text). Keep this folder name and the `.mux16` and `.mux16seq` formats unchanged, so existing presets and sequences keep loading.
- **Mock mode:** `EMSTAT_AGENT_MOCK=1` points the agent's tools at the mock engine and mock connection (`src/agent/mock_engine.py`). The manual controls still drive the real instrument.
- **Example data** in `examples/data/` stay byte-identical to what the application exported. `.gitattributes` turns off line-ending conversion there.

## Code Style

Python 3.10+, PEP 8, 88 characters (Black formatter), Google-style docstrings.

## Project-Specific Patterns

### Serial Communication
- Always use XON/XOFF flow control (pyserial `xonxoff=True`), as the PalmSens communication protocol requires
- Terminate every command with `\n` (LF only, never CR)
- The device echoes the first character of a command; strip it before parsing the response
- Read timeouts: 5 s for commands, 60 s or more during measurements

### MethodSCRIPT
- Values use SI prefix notation: `500m` = 0.5, `100u` = 0.0001
- Integer values carry an `i` suffix: `0x3FFi`, `16i`
- No empty lines inside a script (the device reads one as the end of the script)
- Every script MUST include `on_finished:` followed by `cell_off`

### MethodSCRIPT Firmware
- Firmware 1.6 or later is required for the compact `loop i <= e` multiplexer pattern with `set_gpio i`
- `store_var` integer values MUST have the `i` suffix: `store_var i 0i aa` (not `0 aa`)
- `add_var i 0b01`: use binary format for the GPIO address increment
- `meas_loop_ca` argument order: `p c <e_dc> <t_interval> <t_run>` (interval before run)
- `meas_loop_eis`: the final argument is the DC potential (manual section 14.46), not a flag; pass `e_dc` or `i_dc`, not `0`
- SI values are an integer mantissa plus a prefix (`2565`, `100k`, `500m`). A decimal mantissa (`2.565k`) is rejected with `e!4004`. `_format_si` enforces this; never build values with decimals by hand
- **The EIS current range is selectable** (`eis_range_mode`: `"static"` or `"auto"`, static by default). `"static"` pins the range (`set_autoranging ba {cr} {cr}`), because range switching inside the sweep loop corrupts the spectrum of some cells on firmware 1.6.01 (the low-frequency Nyquist arc reverses or Z' goes negative). `"auto"` emits `set_autoranging ba 1n {cr}`, which high-impedance two-electrode cells need. In `"auto"`, `cr` is the ceiling; in `"static"`, it is the pinned range. The options live in `scripts.EIS_RANGE_MODES`, the single source for the GUI and the agent. Do not hard-pin EIS: the right choice depends on the electrode setup. Mode-2 techniques (CV, CA and the others) keep real autoranging; CA alone also offers `range_mode` `"fixed"` (`set_autoranging {cr} {cr}`), and its default `"auto"` must keep sending the old script byte for byte (`tests/techniques/test_ca_range_mode.py`). Mode 3 has its own range ladder (`100n, 1u, 6u, 13u, 25u, 50u, 100u, 200u, 1m, 5m`); the mode-2 values `2u` and `63u` return no data in mode 3 (see `parameter_form.current_ranges_for`)
- **The acquisition fraction is optional for CA, set by the application for CV, and off by default.** In a CV only `cancel_mains` sets it (`scripts.run_only_params`): do not give it a field, a tool argument or a place in presets again, because it follows from the mains frequency, the step and the scan rate. `acquisition_frac` (no entry in `_DEFAULTS`) writes `set_acquisition_frac {fraction}` directly after `set_pgstat_mode 2`; it must follow that command, which sets the fraction back to 0.25 (manual v1.10 section 14.16.1). Without the key the script must stay byte for byte the old one (`tests/techniques/test_ca_acquisition_frac.py`, `test_cv_acquisition_frac.py`). Write the literal only through `scripts.format_acquisition_frac`, which rounds to six decimal places (one third is `333333u`); `_format_si(1 / 3)` alone gives an 18-digit integer. Never write `set_acquisition_frac_autoadjust`: it is for the EmStat4 and Nexus only (section 14.16.2). The window's CA form shows the key as the optional **Measuring share** field (`src/gui/optional_number_edit.py`, built for every name in `scripts.optional_params`). An empty field must leave the key out of the parameters, never send 0.25; a wrong value must be refused before the run or the save (`parameter_form.optional_param_problem`), never dropped and never replaced by the default. Presets and sequence steps keep the key, and files without it must load unchanged (`tests/gui/test_ca_acquisition_frac_form.py`, `_window.py`, `_sequence.py`). Run on the instrument through the agent's tool: CA on a dry strip (2026-12-27) and in buffer (2026-12-29, points 48.35 ms apart), and CVs in buffer (2026-12-29, 0.02 to 0.4 V/s, steps of 2 to 10.8 mV; see the README). The window's field only with a simulated instrument
- **The CA samples per point are optional and off by default.** `samples_per_point` (CA only, no entry in `_DEFAULTS`, registered beside `acquisition_frac` in `scripts._OPTIONAL_PARAMS`) makes the instrument take N samples for every stored point; the engine stores the mean of each N. Without the key the CA script must stay byte for byte the old one and no averaging code may run (`tests/techniques/test_ca_samples_per_point.py`, `tests/engine/test_ca_samples_per_point_run.py`). With it only the interval of `meas_loop_ca` changes, to `t_interval / N`; `t_interval` stays the spacing of the stored points everywhere else (the parameters, the files, the `.pssession` method block). Take the instrument's interval from `scripts.sample_interval` only, and check the value with `scripts.validate_samples_per_point` only: an integer of 2 or more, `t_interval / N` at least 0.002 s (500 samples a second is the fastest the instrument kept time at), `t_interval` in whole microseconds that N divides. The engine counts the time of a stored point (`t0 + ((k + 1) * N - 1) * t_interval / N`) and never averages arrival times; it drops samples that do not fill a block (at the end of a channel's run, a round or the measurement, and at Halt and Resume, where the count of time starts again) and never stores a short one; it counts them per channel in `MeasurementResult.samples_left_out`, which the status bar, both CSV headers, the `.pssession` file (`SamplesLeftOut`) and the agent's result show, and `scripts.expected_left_over` tells the window before a run; it takes range and status from `models.visit_metadata`, so a late or overloaded sample stays visible on its point. Average through `measurement_engine._averaged_point`, which the `ca_alt_mux` visits share; do not add a second averaging path or a store of the fast samples. The window shows the key as the optional **Samples per point** field. A new optional parameter needs an entry in `parameter_form.OPTIONAL_FIELDS`, not a copy of the field code. An empty field must leave the key out; a wrong value must be refused before the run or the save, never rounded and never dropped. Run on the instrument through the agent's tool on 2026-12-27, with the electrode in liquid (see the README); from the window's field only with a simulated instrument
- **Do not average small, fast steps in a CV.** `samples_per_point` is for CA only. It was tried for CV (2026-12-29): the hum went, but the curve got a ripple of its own of 22 to 49 nA every 34.4 mV (64 of the instrument's 0.53724 mV steps), which changed with the current range, false steps of up to 0.3 uA where the range changed, and on one held range a curve that crossed itself. Most likely each fast sample holds a share of the charging current. A CV keeps hum out with `acquisition_frac` instead, at its normal step
- **Mains noise cancelling is one function.** `mains_cancel.cancel_mains(technique, params, mains_hz, n_channels=...)` is the only place that decides which settings keep hum out; the window's switch, `SequenceRunner.from_sequence` and the agent's `mains_hz` all call it, and a new technique is added there. It never changes an SWV frequency by more than 5%, never changes the step or scan rate of a CV, never replaces a number of samples the person set, never adds samples to a CA that has its own `acquisition_frac`, and never lets a round of the alternating CA outgrow a `t_interval` it fitted in (this needs `n_channels`). In the window the switch is at 60 Hz until the person picks another (`app_settings.get_mains_cancelling_hz`; Off is stored as 0, so a missing value never means Off). Everything below the window (`TechniquePanel` alone, `SequenceRunner`, the run tools without a switch) has it off, and off, every script must stay the old one. It is applied when a run is built, never written into the form, a preset or a sequence; after an agent's run the form shows `TechniqueConfig.asked_params`. On the instrument ran: the CA settings (50 samples at 0.1 s), a CV at 0.02 to 0.4 V/s with steps of 2 to 10.8 mV, and SWV at 25, 30 and 10 Hz; `docs/mains_check.md` is the bench check
- **Mains hum in a CV is folded to a slow wave.** The instrument rounds `e_step` to whole steps of 0.53724 mV: 5 mV at 100 mV/s is a point every 48.352 ms, where 60 Hz shows at 2.05 Hz. `src/techniques/mains.py` holds this arithmetic; never work it out from the nominal step or repeat it elsewhere. `src/agent/mains_ripple.py` looks for the wave in every CV result, and a channel with `elevated` hum must not be called clean. Its limits were set on saved CVs (no false `elevated` at 212 made-up places in 280 files): test a change of them the same way, not on made-up curves only
- **Sweeps hold at `e_begin` on the selected channel.** For techniques in `scripts._HOLD_AT_E_BEGIN` (CV, LSV, SWV, DPV, NPV, ACV), `generate()` prepends `start_hold_lines` (`set_e {e_begin}`, `wait {t_eq}`) to the technique body and skips its generic wait, so `t_eq` is spent once per channel after the MUX select. Without it a multichannel sweep steps a floating pad straight to `e_begin` and the first point overloads on any range (seen on Pt black). `tests/techniques/test_sweep_start_hold.py` checks the order on all three script paths
- **EIS equilibrates at `e_dc` on the selected channel.** `_gen_eis` emits `set_e {e_dc}` and then `wait {t_eq}` inside the technique body, and `generate()` skips its generic wait for techniques in `_SELF_EQUILIBRATING`. A wait placed first would hold the cell at 0 V, and on multichannel runs the generic wait fires before the GPIO set-up, so it would bias whichever channel a previous script left selected. As a result `t_eq` is spent once per channel (`t_eq=60` on 16 channels takes 16 min). `tests/techniques/test_eis_equilibration.py` checks that `set_gpio` precedes `set_e` on all three script paths
- **EIS Rct is meaningful only if the -Z'' semicircle apex is captured.** When the maximum of |Z''| lies at the lowest swept frequency, `vendor_analysis._eis_apex_assessment` sets `rct_ohm`, `peak_frequency_hz` and `time_constant_s` to null and reports `rct_lower_bound_ohm` instead. Rs and |Z| at 1 kHz stay valid

- **A DPV pulse must take less than half of a step.** The instrument answers a longer one with an error (manual v1.6 section 14.35), so `scripts._validate_dpv_pulse` refuses it first, with the step the instrument really makes (4.835 mV for 5 mV). The manual's own rule at 5 mV and 50 ms gives 0.05 V/s, which is why the default is 0.04. The hum cancels when `t_pulse` is whole mains cycles (`mains_cancel._cancel_dpv`). Run on the instrument through the agent's tool on 2026-12-29 (one scan in plain buffer, 5 mV, 50 mV for 50 ms, 0.04 V/s): no late or overloaded point, and 60 Hz hum of about 2% of the current left (half-height: 4 nA at 150 to 200 nA, 20 nA at 965 nA), cause not known. Three more scans at 0.04144 V/s (a step of 4.835 mV then lasts 7 whole mains cycles) scattered by 0.8 instead of 4.2 nA; the hum is a steady offset there
- **CA time is counted, not clocked.** Sample k (from 0) of a channel's run is at `t0 + k * scripts.sample_interval`, where t0 is the time the engine read the first one; a new channel, a new round and the first sample after Resume start a new count. So does every sample flagged "timing not met", at its arrival time less what the reader was already behind, and never before its counted time. Lines of a fast read arrive in bursts, so never take any other CA time, or a charge, from arrival times. `MeasurementResult.samples_late` counts the flagged samples per channel; the status bar, both CSV headers, the `.pssession` file (`SamplesLate`) and the agent's result show it when there are any. The engine does this once, for plain CA and for `samples_per_point`, so the plot, the CSV files and the `.pssession` time and charge agree. The other techniques keep arrival times (`tests/engine/test_ca_counted_time.py`)

### MUX16 Addressing
- Hardware labels are 1-indexed (CH1-CH16); GPIO addresses are 0-indexed
- **WE and RE/CE are independently addressable.** Two 16:1 multiplexers: bits[3:0] select the WE, bits[7:4] the RE/CE pair. `MuxController.channel_address(channel, re_ce_channel=1)` encodes both. The electrode configuration modes build on this: external RE/CE at CH15, on-board RE/CE at CH16, and manual pairing among CH1-CH14
- The `re_ce_channel=1` default keeps the older "shared RE/CE on position 1" wiring working; it is not a hardware limit
- Whether RE/CE is physically shared is a wiring choice, not a code one. See `docs/enclosure_design.md`, the single source of truth for enclosure wiring
- Enable bits (9:8) are inverted: 0 = enabled, 1 = disabled

### Data Packet Decoding
- Packet format: `Pvar1;var2;...varN\n`
- Variable: 2-character type code + 7-character hex value + 1-character SI prefix
- Decode: `(hex_to_uint(value) - 2^27) * 10^(SI_exponent)`
- Variable types: `da` = set_potential, `ab` = potential, `ba` = current, `cb` = impedance, `ca` = phase, `cc` = zreal, `cd` = zimag, `dc` = set_frequency
- All currents share the `ba` code, and the parser keys values by name, so a packet can carry only one current. SWV therefore packs only the net current; never add `pck_add f` or `pck_add r`
- Metadata after a variable (manual v1.8, Table 4): `,1X` status bits (1 timing not met, 2 overload, 4 underload, 8 overload warning), `,2XX` range index (EmStat Pico: Tables 38 and 39, in `src/comms/reading_metadata.py`). Keep "not sent" (None) apart from 0. The PSTrace `C`/`S` codes are different numbers; convert only through `reading_metadata.pstrace_range_code` / `pstrace_status_code`

### Threading
- GUI thread: never perform serial I/O or blocking waits
- Engine thread (QThread): all serial communication happens here
- Data flow from the engine to the GUI goes through Qt signals only (no shared mutable state)
- Abort, halt and resume are sent from the GUI thread through `PicoConnection`'s locked write
- The agent runs its own asyncio loop in a worker QThread and reaches the GUI and the engine only through `src/agent/bridge.py` (see `architecture.md`)

### Error Handling
- Serial disconnection: emit an error signal and set the connection state to disconnected; never raise in the GUI thread
- MethodSCRIPT errors: parse the device error codes (Appendix A of the communication protocol) and show them in the status bar
- Always validate channel numbers (1-16) before generating multiplexer scripts

## Dependencies

`requirements.txt` is the single source of truth for versions; `requirements-lock.txt` records the exact set that the tests passed with. One upper bound is load-bearing: `PyQt6<6.11`. The 6.11.x wheels import `icuuc.dll` but ship no ICU, so every Qt import fails. Do not relax it without re-testing.

## Domain Terminology

| Term | Definition |
|------|------------|
| MethodSCRIPT | PalmSens scripting language that runs on the instrument |
| MUX16 | 16-channel multiplexer board; WE (bits[3:0]) and RE/CE (bits[7:4]) independently addressable |
| pck | Packet: data output block in MethodSCRIPT (`pck_start`, `pck_add`, `pck_end`) |
| SI prefix | One character for a scale factor (a, f, p, n, u, m, space, k, M, G, T, P, E) |

## File Organization

- Keep new files under 300 lines where practical
- Exports: one folder per run, `YYYYMMDD_HHMMSS_<technique>/`, with per-channel CSV files and one `.pssession`

## Reference Documentation

- [MethodSCRIPT v1.6 manual](https://assets.palmsens.com/app/uploads/2024/08/MethodSCRIPT-v1_6.pdf)
- [EmStat Pico communication protocol v1.5](https://www.palmsens.com/app/uploads/2025/03/Emstat-Pico-communication-protocol-V1.5.pdf)
- [Getting Started with the EmStat Pico MUX16](https://assets.palmsens.com/app/uploads/2021/06/Getting-Started-with-the-Emstat-Pico-MUX16.pdf)
- [PalmSens MethodSCRIPT examples (GitHub)](https://github.com/PalmSens/MethodSCRIPT_Examples)
