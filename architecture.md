# System Architecture

## Overview

ChatStat has five layers plus an embedded agent. The communication layer handles serial I/O, the MethodSCRIPT protocol and multiplexer addressing. The technique layer turns a technique name and a parameter dictionary into a complete MethodSCRIPT program. The engine runs that program on the instrument in a background thread and streams parsed data points; a sequence runner chains runs. The data layer holds the models, the exporters, the incremental writer and the preset and sequence stores. The GUI (PyQt6 with pyqtgraph) shows the controls and one live-plot tab per run. The agent reaches the instrument only through the same engine.

## Design Principles

1. **Thread separation** - serial I/O and measurement execution run in a QThread; the GUI never blocks on hardware
2. **Signal-driven updates** - measurement data flow to the GUI through Qt signals (thread-safe, decoupled)
3. **Script generation, not hardcoding** - techniques are parameterized MethodSCRIPT templates, not stored command strings
4. **Safety first** - every generated script includes `on_finished: cell_off`; abort is always available
5. **One engine** - the sequencer and the agent drive the same `MeasurementEngine` as the Start button; there is no second execution path

## System Components

### Communication Layer (`src/comms/`)
```
Serial connection management and MethodSCRIPT protocol handling.
- Interface: UART 230400/8N1 via pyserial with XON/XOFF
- Protocol: MethodSCRIPT command/response with hex data packet decoding
- MUX: GPIO-based channel addressing for the 16-channel multiplexer
```

### Technique Layer (`src/techniques/`)
```
MethodSCRIPT generation for each technique.
- Shared preamble (potentiostat mode, current range, bandwidth)
- One body generator per technique, composed with multiplexer addressing
- on_finished: cell_off in every script
- _VERIFIED_TECHNIQUES decides what the GUI offers
```

### Engine Layer (`src/engine/`)
```
Measurement orchestration in a background thread.
- Builds MethodSCRIPT from technique + parameters + channel list
- Sends the script to the device and streams parsed data points via Qt signals
- Handles halt/resume/abort commands during execution
- SequenceRunner chains runs through the same engine
```

### Data Layer (`src/data/`)
```
Data models, file export, incremental auto-save, presets and sequences.
- Dataclasses for technique configs, data points, results and channel data
- CSV export with per-channel files and a provenance header
- .pssession export in PSTrace's format (readable by PSTrace and by the vendored analysis code)
- Incremental CSV writer for crash-safe auto-save at multiplexer loop boundaries
- Presets and sequences persisted as versioned JSON outside the repository
```

### GUI Layer (`src/gui/`)
```
PyQt6 application with pyqtgraph live plotting.
- Main window with docked panels (settings, log, sequence, agent)
- Real-time plot updates via signals from the engine thread
- Technique-aware axes and plot types (Nyquist with a Bode view for EIS)
```

### Agent (`src/agent/`)
```
Embedded language-model agent.
- Runs its own asyncio loop in a worker QThread
- Tools build the same TechniqueConfig as the GUI and hand it to the same engine
- Reaches Qt objects only through the bridge (see the last section)
- Optionally served to outside MCP clients from inside the window (mcp_server.py)
```

## Module Structure

### Module: `comms`

#### `serial_connection.py`
**Purpose:** Manage the serial connection to the EmStat Pico
**Key Classes:**
- `PicoConnection` - connect/disconnect, send commands and scripts, read responses; writes are serialized by a lock so abort, halt and resume from the GUI thread cannot interleave with a script being streamed
**Interfaces:**
- `connect(port: str) -> None`
- `disconnect() -> None`
- `send_command(cmd: str) -> str`
- `send_script(lines: list[str]) -> None` - refuses any line that contains a line break
- `read_response(timeout: float | None = None) -> str` - one complete line, or an empty string when the port stayed silent for `timeout`
- `set_timeout(timeout: float) -> None` - the timeout of commands and of `read_response()` without an argument
- `get_firmware_version() -> str`

**Reading in blocks.** `read_response` hands out lines from the connection's own buffer (`_rx`) and fills it with everything the driver holds in one call (`in_waiting`, then one `read`); with nothing waiting it blocks for the first byte of the next block. A line is handed out only when its line feed has arrived, so a timeout in the middle of a line returns an empty string and keeps the start for the next call. `serial.Serial.readline` must not be used on the data path: it reads one byte per call, and each call is four driver calls on Windows, about 120 for one 30-byte chronoamperometry line. The port's own timeout is changed only when a read needs a different value (`_set_port_timeout_locked`): pyserial reconfigures the whole port on every assignment, also of the value it already has, so setting it before each line and putting it back afterwards cost two reconfigurations per data point. Every reader states the timeout it needs: `read_response` its argument or the command timeout, `send_command` the command timeout. `send_command`, `send_script` and `wait_until_idle` drop what is left in `_rx`, since those bytes belong to an earlier exchange. The blocking read is made outside the write lock, so abort, halt and resume can be written while a read waits. `tests/comms/test_buffered_reader.py` checks all of this on a port double; `tests/comms/fake_pico_port.py` is a port double with a simulated instrument behind it (its own clock, a receive buffer of fixed size, flow control that makes the instrument late, and counters for read calls and port reconfigurations).

**Script start.** `send_script` sends the abort command and then calls `_discard_stale_input_locked`: wait 0.2 s, purge the receive buffer, then read and discard until nothing has come for 0.1 s (0.3 s in all when nothing is left over, as before; 3 s at most). One purge is not enough after a run that was cut off with the reader behind: the buffer is full, flow control holds the instrument, and the purge is what lets it send the lines it still holds. They arrive after the purge and look like data of the new run. What arrives after the purge is counted and logged as a warning (`tests/comms/test_script_start_discard.py`).

#### `protocol.py`
**Purpose:** MethodSCRIPT data packet parsing and variable type mapping
**Key Classes:**
- `PacketParser` - decode `P...` data lines into measurement values
**Key Functions:**
- `decode_value(hex_str: str, prefix: str) -> float` - 28-bit hex + SI prefix to float
- `parse_packet(line: str) -> dict[str, float]` - full packet line to named values
- `parse_var_type(code: str) -> str` - 2-character code to variable name
**Constants:**
- `SI_PREFIXES` - prefix characters to exponents
- `VAR_TYPES` - 2-character codes to measurement quantities
- `STATUS_TIMING_NOT_MET`, `STATUS_OVERLOAD`, `STATUS_UNDERLOAD`, `STATUS_OVERLOAD_WARNING` - the status bits (1, 2, 4, 8) of the metadata sent with a measured value (MethodSCRIPT manual v1.8, Table 4)

**Metadata:** after a variable come comma-separated fields, each one ID character and a hexadecimal value: ID 1 the status (one character), ID 2 the range index (two characters), ID 4 a noise level (not kept). `ParsedVariable` keeps `status` and `current_range` as sent, None when a field is absent. `ParsedPacket.current_status` and `ParsedPacket.current_range` read them from the measured current (`ba`) only, so an EIS packet's fields are never taken for a current's; `has_overload` is unchanged (the overload bit of any variable).

#### `reading_metadata.py`
**Purpose:** What a range index and a status mean, and their codes in a PSTrace session file
**Key items:**
- `EMSTAT_PICO_RANGES` - range index to `CurrentRangeInfo` (manual name, underload level, maximum, PalmSens's own range number), copied from Tables 38 (low speed, 0x00-0x0B) and 39 (high speed, 0x80-0x89); `range_info`, `range_name`
- `status_flags(bits)` - names of the bits set; `STATUS_LEGEND` - the one-line legend the CSV header and the agent notes share
- `pstrace_range_code(range_id)` - the session file's `C` field: PalmSens's `CurrentRanges` number minus one (read back from files PSTrace wrote for 1 uA, 100 uA, 1 mA and 5 mA; the others follow the same rule and are unchecked); an unknown index gives 3, what every point carried before
- `pstrace_status_code(bits)` - the session file's `S` field, one status per reading (0 OK, 1 overload, 2 underload, 3 overload warning; the most serious wins; timing not met has no code there)

#### `mux.py`
**Purpose:** MUX16 channel address calculation and GPIO script generation
**Key Classes:**
- `MuxController` - channel addressing and MethodSCRIPT snippets for the multiplexer
**Interfaces:** (WE and RE/CE are independently addressable. The `re_ce_channel` default of 1 keeps the older shared-RE/CE wiring working; it is not a hardware limit. The per-working-electrode RE/CE table builds on this.)
- `channel_address(channel: int, re_ce_channel: int = 1) -> int` - to a 10-bit GPIO address (bits[7:4] = RE/CE, bits[3:0] = WE)
- `gpio_config_script() -> list[str]` - MethodSCRIPT lines that configure the GPIO pins
- `select_channel_script(channel: int, re_ce_channel: int = 1) -> list[str]` - switch the channel
- `scan_channels_script(channels: list[int], re_ce_channels: list[int] | None = None) -> list[str]` - loop over the selected channels: a compact loop when RE/CE is constant, explicit per-channel blocks when it varies
- `scan_channels_script_with_body(...)` - as above, with a technique body composed into the loop

### Module: `techniques`

#### `scripts.py`
**Purpose:** Generate MethodSCRIPT for each electrochemical technique
**Structure:** a shared preamble, one body generator per technique (`_gen_<technique>`), default parameters in `_DEFAULTS`, and the verified set `_VERIFIED_TECHNIQUES` that the GUI exposes
**Interfaces:**
- `generate(technique: str, params: dict, channels: list[int], re_ce_channels: list[int] | None = None, ...) -> list[str]` - the full script
- `supported_techniques() -> list[str]` - the verified techniques
- `technique_params(technique: str) -> dict` - default parameters for a technique
- `CURRENT_RANGES`, `EIS_CURRENT_RANGES`, `EIS_RANGE_MODES` - the single source of the range ladders and EIS range modes for the GUI and the agent
- `RANGE_MODES` (`auto`, `fixed`), `RANGE_MODE_TECHNIQUES` (`ca` only) and `validate_range_mode(technique, params)` - the CA current-range mode. `_preamble` writes `set_cr {cr}` and then `set_autoranging 100n {cr}` for `auto` (the default; a missing key means `auto`, so every earlier script is unchanged) or `set_autoranging {cr} {cr}` for `fixed` (equal minimum and maximum disable autoranging, manual v1.8 section 14.13.5). The two scripts differ in that line only. A value outside `RANGE_MODES`, or `fixed` for another technique, raises in `TechniqueConfig.__post_init__` and again in `generate`, so it is never run as `auto`. `set_cr` and the two-argument `set_autoranging` are deprecated in manual v1.8 but supported; they stay so the default script stays the one run on the instrument
- `ACQUISITION_FRAC_KEY` (`acquisition_frac`), `ACQUISITION_FRAC_TECHNIQUES` (`ca` and `cv`), `optional_params(technique)`, `validate_acquisition_frac(technique, params)` and `format_acquisition_frac(value)` - the acquisition fraction, optional for CA and set only by mains noise cancelling for a CV (`run_only_params`, below): the share of each `meas_loop_ca` interval, or of each `meas_loop_cv` step, in which the converter measures (`set_acquisition_frac`, manual v1.10 section 14.16.1; EmStat Pico, MethodSCRIPT 1.3 and later). The key has no entry in `_DEFAULTS`, so a run without it has no such key in its parameters. The window's forms (the Technique panel and each sequence step) show every name in `optional_params(technique)` as one optional field after the defaults; for this key it is **Measuring share**, an `OptionalNumberEdit` that is empty by default, and an empty field leaves the key out (`parameter_form.read_param_widgets`), so Start sends the old script. Without the key `_preamble` writes nothing and the instrument keeps the 0.25 that `set_pgstat_mode` sets; with it, `_preamble` writes one line, `set_acquisition_frac {fraction}`, directly after `set_pgstat_mode 2` (that command sets the fraction back to 0.25, so the line must follow it). The manual requires a fraction greater than 0 and smaller than 1. The literal is an integer and an SI prefix (`250m` in the manual); the manual gives no digit limit, so the value is rounded to six decimal places first (one third is `333333u`, one sixth `166667u`), because `_format_si` alone would write one third as an 18-digit integer. A value that is not a number, or not greater than 0 and less than 1 after rounding, or the key on another technique, raises in `TechniqueConfig.__post_init__` and again in `generate`. `TechniqueConfig` keeps the rounded value in its parameters (in a copy of the dict when the value changes), so the result, the CSV `# Parameters:` line, the `.pssession` method block (`ACQUISITION_FRAC=`, the application's own key, not one PSTrace reads) and the tool result all carry the value the script carried. `build_technique_config` accepts the defaults plus `optional_params(technique)`. Presets and sequence steps keep the key when it is set: their `params` are free dictionaries, so the `.mux16` and `.mux16seq` formats are unchanged and files without the key load as they are. The agent's `save_preset` and `save_sequence` save it for CA and refuse a wrong value, or the key on another technique, through `build_technique_config` (`preset_tools._config_from_step`). They refused every optional parameter while the window had no field for it; `tests/gui/test_ca_acquisition_frac_form.py` now checks that the form has a field for every optional parameter of every technique. In the window a wrong value is never dropped and never replaced by the default: the field returns the text as typed, `parameter_form.optional_param_problem` turns the rule of `validate_acquisition_frac` into one sentence, and Start, Save Preset, and the Sequence dock's Run and Save refuse with that sentence before anything is sent or written; `TechniqueConfig` still refuses behind them. `set_acquisition_frac_autoadjust` (section 14.16.2) is for the EmStat4 and Nexus only and is never written. Run on the instrument through the agent's tool on 2026-12-27 (EmStat Pico, one channel, dry strip, intervals of 0.099 and 0.1 s): the real measuring time is about 0.893 of the interval times the share, so at 0.1 s with 60 Hz mains 0.373 gives two whole mains cycles and 0.1866 gives one. Also in buffer at 48.35 ms (2026-12-29): 0.386 left 1 nA of hum, the default 46 nA; and in CVs with points 24 to 242 ms apart, with under 1 nA left. Not measured: other intervals and 50 Hz mains. The window's field, presets and sequences are tested with a simulated instrument only. The manual says the measuring time is shared between the signals measured (CA measures potential and current) without saying how
- `run_only_params(technique)`, `refuse_run_only_params(technique, params)` - parameters that only the application adds to a run: `acquisition_frac` for a CV, which follows from the mains frequency, the step and the scan rate. No form shows it and no tool takes it; `run_cv`, `save_preset`, `save_sequence` and a sequence step that name it are refused (`sequence.build_config`). `build_technique_config` and `TechniqueConfig` let it pass, because a run with hum cancelling carries it, and the result and the files name it
- `SAMPLES_PER_POINT_KEY` (`samples_per_point`), `SAMPLES_PER_POINT_TECHNIQUES` (`ca` only), `validate_samples_per_point(technique, params)` and `sample_interval(technique, params)` - the optional CA block averaging: the instrument takes N fast samples for every stored point and the engine stores their mean. Like the acquisition fraction the key has no entry in `_DEFAULTS`; both are registered in `_OPTIONAL_PARAMS`, so `optional_params("ca")` returns `acquisition_frac` and `samples_per_point`. Without the key the script and the engine's code path are the old ones. With it one value of the script changes: `_gen_ca` writes `meas_loop_ca p c {e_dc} {t_interval / N} {t_run}` (through `_format_si`; `sample_interval` is the one place that divides, and it returns the value the script's text carries: `_format_si` rounds some intervals with many digits, 1/300 s is written `3m`), while `t_interval` in the parameters stays the spacing of the stored points and `t_run` the length of the run. The rule is one function, `_sample_plan`, behind `validate_samples_per_point`, and every path goes through it (the agent tool, Start, presets, sequences, `TechniqueConfig.__post_init__` and `generate`): N is an integer of 2 or more (a float with a fractional part, a bool and a string are refused; a whole float such as the 50.0 JSON may carry is accepted, and `TechniqueConfig` keeps it as an integer); `t_interval / N` is at least 0.002 s (on the instrument 500 samples a second arrived on time, and at 1000 a second nearly every sample was flagged late); `t_interval` is a whole number of microseconds that N divides, so the N samples span `t_interval` exactly. The rule works in integer microseconds, not in floats. Each refusal is one sentence with the numbers: the largest N for the interval, or the nearest values that divide it. In the engine (`_run_measurement`) the packets of a channel's run are buffered, and one `DataPoint` is stored and emitted for every N. `_averaged_point`, which the `ca_alt_mux` visit averaging uses too, gives the mean of every variable, `overload` if any sample had it, and range and status from `models.visit_metadata` (the range when all samples share it, else None; the status bits combined with a bitwise or), so a late or overloaded sample stays visible on its point. The time of a point is counted, not averaged: stored point k (from 0) of a channel's run is at `t0 + ((k + 1) * N - 1) * (t_interval / N)`, the counted time of its block's last sample (see `measurement_engine.py` below). Stored points are therefore exactly `t_interval` apart although the lines arrive in bursts, and the first one lies at its block's last sample. Samples that do not fill a block when the channel's run, the round or the measurement ends (the end-of-loop marker, the end of the read loop, an abort, a read or device error) are dropped, counted per channel in `result.samples_left_out` and logged at info level (`_drop_unfinished_block`), never stored as a short block. The count is shown and saved: `MeasurementResult.left_out_note` in the status bar, the export question, the plot tab's hover text and the agent's result (`samples_left_out`), a `# Samples left out:` header line in both CSV files (`exporters.sample_count_lines`; the auto-saved file's line is corrected when it is closed, because a continuous run goes on counting after the header is written) and `SamplesLeftOut` in the `.pssession` file, by channel. A run without the setting has none of these. Before a run `scripts.expected_left_over` works out the number from `t_run`, and **Start** and the Sequence dock's **Run** ask first when it is not 0 (`parameter_form.left_over_notice`). The window goes on working behind that question, so after a Yes both make their checks again (another driver, the connection, a busy engine: `_start_refused`); the buffer and the count start again with every channel and every round. They also start again at the first sample read after `resume()` (the engine counts its calls), so a mean never holds samples from both sides of a Halt, and the pause shows in the stored times as it does in a run without the setting. The mean is taken before `result.add_point` and `data_point_ready`, so the live plot, the auto-saved CSV, the result, the agent's summary and the exports hold the stored points only; the fast samples are kept nowhere. Nothing else reads the sample rate: the CA read timeout is flat, `request_limits` counts `t_eq + t_run`, the mock engine and `pssession_curves` work with stored points, and the fast-read code in `serial_connection.py` and `plot_widget.py` does not key on `t_interval`. The key is saved like `acquisition_frac`: `samples_per_point=50` on the CSV `# Parameters:` line and `SAMPLES_PER_POINT=50` in the `.pssession` method block (the application's own key; `T_INTERVAL` there stays the stored spacing). It combines with `acquisition_frac`, which then applies to each fast sample; the two are not coupled. In the window it is the optional **Samples per point** field (`parameter_form.OPTIONAL_FIELDS`). Tested with a simulated instrument (`tests/techniques/test_ca_samples_per_point.py`, `tests/engine/test_ca_samples_per_point_run.py`, `tests/agent/test_ca_samples_per_point_tool.py`, `tests/gui/test_ca_samples_per_point_form.py`, `_window.py`, `_sequence.py`): on the instrument it ran three times through the agent's tool (2026-12-27, 60 s each, electrode in liquid, no late sample; figures in the README), never from the window's field, and a session file with the key has not been opened in PSTrace

#### `mains.py`
**Purpose:** The arithmetic of mains hum in sampled data, in one place
**Interfaces:**
- `real_cv_step(e_step) -> float`, `cv_point_interval(params) -> float` - the step the instrument makes (`e_step` rounded to whole steps of 0.53724 mV, read from saved CVs) and the time a CV point really takes (that step over the scan rate)
- `folded_frequency(mains_hz, interval_s) -> float` - where hum shows in data sampled at that interval
- `mains_cycles(share, interval_s, mains_hz)`, `hum_left(cycles)`, `covers_whole_cycles(cycles)` - what a measuring share averages over (with the factor 0.893 measured on chronoamperometry at 0.1 s and confirmed at 48 ms, `REAL_ACQUISITION_SHARE`) and what it leaves
- `whole_cycle_share(interval_s, mains_hz)`, `cv_mains_share(params, mains_hz)` - the share for the fewest whole cycles that is not below the instrument's default, 0.8 at most; `ValueError` with the shortest usable point time otherwise
- `describe_cv_share(params, share)` - the same in numbers, for the tool result
- `hum_left_in_mean(samples, sample_interval_s, mains_hz)` - what a mean of fast samples leaves, for CA

#### `mains_cancel.py`
**Purpose:** Mains noise cancelling, the one switch for all techniques
**Interfaces:**
- `cancel_mains(technique, params, mains_hz, *, n_channels=None) -> MainsSettings` - the settings to run, those that were changed, a sentence for the person and a state: `cancels`, `not_possible` (nothing near the asked settings works; they are returned unchanged) or `not_used` (EIS). CA gets `samples_per_point`, a CV `acquisition_frac` (its step, scan rate and ranging stay), the alternating CA `samples_per_visit`, SWV a frequency of mains / 2n within 5% of the asked one. It never replaces a number of samples the person set and adds none to a CA with its own `acquisition_frac`. With `n_channels` the alternating CA is `not_possible` when a round that fitted in `t_interval` no longer would (`scripts.alternating_round_s`, which `generate` paces the rounds with)
- `not_cancelled(technique, params, mains_hz, *, n_channels=None)` - the reason only, for the question before a run

### Module: `data`

#### `models.py`
**Purpose:** Dataclasses for measurements, channels and technique configuration
**Key Classes:**
- `TechniqueConfig` - technique name, parameter dict, channels, per-WE RE/CE list and its wiring label; validated in `__post_init__` (channel bounds, pairing length, current-range token form). The label (`external` / `on_board` / `manual`) is internal: `wiring_mode_for(re_ce_channels)` derives it from the table (all 15, all 16, anything else), so the GUI and the electrode setups never ask for it. Callers that pass a label with an empty list (the agent, older presets and sequence files) still get the list filled from it, unchanged
- `DataPoint` - one measurement (elapsed time: counted in CA, the arrival time in every other technique; channel, variables, overload flag, and `current_range` and `current_status`: the range index and status bits sent with the current, None when none was sent)
- `visit_metadata(ranges, statuses)` - the metadata of one averaged CA (MUX-Alternating) visit, or of one CA point averaged from `samples_per_point` samples: its range if all samples share one, else None; the status bits of all samples combined
- `MeasurementResult` - the data points of one run, with device metadata
- `ChannelData` - per-channel subset of a `MeasurementResult`

#### `exporters.py`
**Purpose:** Export measurement data to CSV and .pssession formats
**Key Classes:**
- `CSVExporter` - per-channel CSV files with a `#` header. When any point of a channel carries a range or a status, two last columns follow, `current_range` and `current_status` (blank where a point has none), with a `# Reading metadata:` header line; `reading_metadata_columns`, `reading_metadata_header_lines` and `reading_metadata_cells` are shared with `IncrementalCSVWriter`, like `electrode_provenance_lines`, so the two files cannot drift. Without metadata the file is written exactly as before
- `PsSessionExporter` - UTF-16 JSON in PSTrace's .pssession format (implemented in `pssession_exporter.py`). In `pssession_curves.py` each current reading's `C` and `S` come from the point's metadata through `pstrace_range_code` and `pstrace_status_code` (3 and 0 when unknown, the values every reading carried before), and each curve with metadata gets `CurrentRangeIds` and `CurrentStatusBits`, the instrument's own values point by point (ChatStat fields, like `MUXChannel`; PSTrace ignores them). Potential readings are unchanged
**Interfaces:**
- `export_csv(result: MeasurementResult, output_dir: str) -> list[str]`
- `export_pssession(result: MeasurementResult, output_path: str) -> str`

#### `incremental_writer.py`
**Purpose:** Crash-safe incremental CSV writing during a measurement
**Key Classes:**
- `IncrementalCSVWriter` - append-mode CSV writer with fsync. A channel's header is fixed with its first batch; when the range and status first arrive in a later batch, `_add_meta_columns` rewrites that file once (through a temporary file and `os.replace`) with the two columns and the legend line, blank on the rows already written, so no later value is dropped. If the rewrite fails, the old file stays as it was and the channel is not tried again
**Interfaces:**
- `start(technique, params, ...) -> str`
- `flush_points(points: list[DataPoint]) -> int`
- `finish() -> list[str]`

#### `presets.py`
**Purpose:** Measurement preset management, persisted outside the repository
**Key Classes:**
- `Preset` - named measurement configuration (including `electrode_config_mode` and `re_ce_channels`)
- `PresetManager` - load/save/add/delete presets against a versioned `*.mux16` file
**Interfaces:**
- `list_presets() -> list[str]`
- `get_preset(key: str) -> Optional[Preset]`
- `add_preset(key: str, preset: Preset) -> None`
- `load_from_path(path) -> None` / `save_to_path(path) -> None`
**Store:** default `~/.emstat_pico_mux16/presets.mux16`; the on-disk wrapper is
`{"format": "mux16-presets", "version": 1, "presets": {...}}`, and the loader also
accepts the older bare map. The built-in presets (`default_cv`, `default_eis`,
`default_ca`) live in code and are always present in memory.
**Setup by name:** a preset may carry `electrode_setup` (a setup key). Loading
(`read_preset_file(path, setups)`, `PresetManager(path, setups)`,
`load_from_path`) calls `electrode_presets.bind_to_setup`, which takes each
working electrode's RE/CE and the label from the setup and keeps the preset's
`channels` as the electrodes measured (empty: all of the setup's). `setups` is a
map, a callable (the GUI passes its `ElectrodePresetManager`), or None for the
default setups file; it is read only when some preset names a setup. A name
that does not resolve raises in the strict loads; the startup store leaves that
preset out, lists it in `load_problems` (the GUI status bar shows them) and keeps
its raw entry in the file on the next save. `MainWindow._on_preset_selected`
looks the setup up again before applying, and refuses with a warning when it is
gone. `preset_to_dict` omits an empty `electrode_setup`, so a file without one
is written exactly as before; one with a name also keeps the wiring the setup
gave, which is all the previous version (it drops unknown keys) reads.
`tests/data/test_setup_by_name_files.py` checks old files, missing setups and
the previous version's view.

#### `electrode_presets.py`
**Purpose:** Named electrode setups (which working electrodes, how the RE/CE is wired), apart from the measurement presets
**Key Classes:**
- `ElectrodePreset` - channels, one RE/CE position per channel, description, optional device labels, and the derived label `electrode_config_mode`. One wiring model: every setup is a table. `validate()` migrates an entry from an older file (a label of `external` or `on_board` with no RE/CE list) by filling the list with the implied position, then derives the label from the table. Validated at construction by building a `TechniqueConfig`, so the wiring rules are not copied; `wiring()` returns `(label, channels, re_ce)` ready for a run. `tests/data/test_wiring_equivalence.py` and `tests/gui/test_wiring_equivalence_gui.py` hold the five built-ins in their old form and check that each sends the same MethodSCRIPT as before
- `ElectrodePresetManager` - the built-ins plus the person's presets; nothing is written until one is added or deleted. `builtin_electrode_presets()` returns a copy of the built-ins
- `write_electrode_preset_file` writes each entry through `_to_file_dict` in the form the previous version reads: a table that shares position 15 or 16 as its label with an empty RE/CE list (the load migration expands it again), any other table in full with the label `manual`. Every table the wiring rules accept fits one of the two, so a load-save-load round trip is lossless; `tests/data/test_electrode_presets_compat.py` feeds a saved file to a copy of the previous reader's rules
**Store:** a plain, hand-editable JSON file. Its location is a setting: `electrode_presets_path` in `app_settings.json` (File > Electrode Setups File... writes it), else `~/.emstat_pico_mux16/electrode_presets.mux16el`; `resolve_electrode_presets_path` resolves `~`, and a relative path against the settings folder, never the working folder; an explicit `path` argument beats the setting; a stored value that is not a file path, or names a folder, is ignored with a warning. The manager exposes `load_problems`, `reload()` and `use_file(path)`. Wrapper `{"format": "mux16-electrode-presets", "version": 1, "presets": {...}}`. It is a separate file on purpose: the agent's `save_preset` reads a measurement preset file and writes it back, which would drop a second section. The two readers refuse each other's `format`. The file holds only presets the person added or changed; the built-ins (`separate_re_ce`, `on_chip_re_ce`, `per_electrode_re_ce`, `die_16_external`, `die_16_on_chip`) live in code. A file or entry that does not load is skipped and the file is copied to `.bak` before the next save, so nothing is lost. The GUI (`ElectrodeConfigPanel` Setup row, `MainWindow` slots) applies a setup by filling the `ElectrodeWiringPanel` table; a hand edit shows "(Custom)". Measurement presets and sequence steps embed their wiring (a label plus a list, empty for a shared position 15 or 16, as before) and may also name a setup (`electrode_setup`); see `presets.py` above. Names resolve through `find_electrode_setup` (key first, then a display name only one setup has; a shared display name is refused with its keys) and `setup_wiring(name, setups, channels)` (narrowing, derived label); `bind_to_setup` applies that to a preset or step. The manager holds an `RLock` around every read and change, because the agent reads it from its own thread (`get_all` returns a deep copy under the lock). The agent reaches the same store through `MainWindow._electrode_setups_for_agent` (see `setup_wiring.py`). `ElectrodeWiringPanel.set_pairs` sets every row, enabled or not, to the shared position when all the given channels share position 15 or 16. `select_all` extends the enabled rows by one rule: a shared 15 or 16 goes to all 16 rows; any other table enables CH1-CH14 only, pairing new rows with their own position when every enabled row is; no enabled row enables all 16 unchanged. `setup_wiring` returns a setup's channels in ascending order when none are named, the order `selected_pairs` gives, so a setup name gives the same script in the GUI and the agent

#### `sequence.py`
**Purpose:** Sequence model and `*.mux16seq` persistence
**Key Classes:**
- `SequenceStep` - a self-contained step (technique, params, channels, mode, repeat, delay, optional `electrode_setup`)
- `Sequence` - ordered steps with `to_dict` / `from_dict(data, setups)` / `save_to_path` / `load_from_path(path, setups)`; a step that names a setup is bound to it on load as a preset is (`ValueError` naming the step and the setup when it does not resolve). `SequencePanel` loads with its preset manager's setups; the step editor drops the name when the step's channels or RE/CE are edited by hand
**Interfaces:**
- `build_config(step, preset) -> TechniqueConfig` - resolves a step and lets `TechniqueConfig.__post_init__` validate it

#### `app_settings.py`
**Purpose:** Small JSON settings store that works with no running `QApplication`
**Interfaces:**
- `get_last_preset_file()` / `set_last_preset_file(path)`
- `get_export_dir()` / `set_export_dir(path)` / `default_export_dir()`
- agent API key and model (set in File > Agent Settings)
**Store:** `~/.emstat_pico_mux16/app_settings.json`; the path can be overridden, so tests never touch the real store.

### Module: `engine`

#### `measurement_engine.py`
**Purpose:** Run measurements in a background thread
**Key Classes:**
- `MeasurementEngine(QThread)` - runs a measurement and emits data through signals
**Qt Signals:**
- `data_point_ready(DataPoint)` - emitted for each stored data point: one per decoded packet, or one per averaged group of packets (a `ca_alt_mux` channel visit, a CA block of `samples_per_point`)
- `measurement_started(str)` - technique name
- `measurement_finished(MeasurementResult)` - normal completion, carrying the buffered result
- `measurement_error(str)` - error message
- `channel_changed(int)` - multiplexer channel switch (1-indexed)
- `auto_save_completed(str)` - output folder of a completed incremental auto-save
**Interfaces:**
- `start_measurement(connection, config) -> None` - the channels ride on the `TechniqueConfig`
- `abort() -> None`, `halt() -> None`, `resume() -> None`

**Time of a CA point.** Counted, not clocked: sample k (from 0) of a channel's run is at `t0 + k * sample_interval`, where `t0` is the elapsed time at which the engine read the run's first sample and `sample_interval` is the interval in the script. The lines of a fast read arrive in bursts, and a charge integrated over arrival times was off by -27% to +102% in reads at 500 points a second. The count starts again with each channel, with each round of a continuous run and at the first sample after `resume()`, never earlier than the next sample's turn. It also starts again at every sample flagged "timing not met" (with `samples_per_point` too, for each fast sample): the instrument took it after its turn, and how much later only its arrival tells. The new start is `max(counted time, arrival - reader_behind)`, so a stored time is never before the count. `reader_behind` is how far the reader is behind the instrument, summed up over the samples that were on time; it is about 0 for a reader that keeps up. From the first late sample on it can shrink, as the reader catches up, and never grows above its value there: a long wait can then be the instrument's own. Without it a reader that is slower than the instrument would put its whole backlog into the time axis at the first late sample: replayed, a 15 s read with 2 late samples of 3000, 51 s behind when the first one came, got 68 s, against 17 s with it (plain counting gives 15 s; the true length was more than 20 s, estimated from the size of the full buffer). A wait of more than 1 s for one line counts as 1 s there (`_LONGEST_SLOW_LINE_S`): that is a computer that stood still, and after it the lines come at once, so the late sample's arrival is right as it is. The late samples are counted per channel in `result.samples_late` (fast samples too, also those that are averaged away) and shown and saved in the same places as `samples_left_out`: `MeasurementResult.late_note`, a `# Samples late:` line in both CSV files, `SamplesLate` in the `.pssession` file and `samples_late` in the agent's result. Only channels that had a late sample are in it, so a run that kept time is saved as before. A packet without a current keeps its place in the count. A line that never arrives cannot be seen, so the points after it are one interval early. `pssession_curves` integrates the charge over these times and, for CA, leaves a point without a current out of the curve so that times and currents stay paired. The one time array that all channels share in the file's `DataSet` is that of the channel with the most points, and `IntervalTime` is the interval of the run, not a step taken from the times. Every other technique keeps `time.monotonic()` at the read of its line, and the charge of CV and CA (MUX-Alternating) curves is still integrated over those.

`measurement_finished` is emitted from inside the still-running thread, so `isRunning()` can stay true for a moment after it fires. Anything that starts the next run must wait until the engine is idle (the sequence runner re-polls with a short timer).

#### `sequence_runner.py`
**Purpose:** Chain saved presets back to back through the existing engine
**Key Classes:**
- `SequenceRunner(QObject)` - advances a validated queue on `measurement_finished`
**Qt Signals:**
- `sequence_progress(int, int)`, `sequence_finished()`, `sequence_error(str)`
**Interfaces:**
- `from_sequence(engine, connection, sequence, preset_manager, base_export_dir=..., auto_save_all=...) -> SequenceRunner`
- `start() -> None`, `stop() -> None`, `sequence_mode` (property)

### Module: `gui`

#### `main_window.py`
**Purpose:** Top-level application window, layout and menu bar
**Key Classes:**
- `MainWindow(QMainWindow)` - assembles all panels and wires signals and slots

#### `plot_widget.py`
**Purpose:** Live pyqtgraph plot with per-channel curves
**Key Classes:**
- `LivePlotWidget(pg.PlotWidget)` - real-time plot with a fixed sixteen-color channel palette
**Interfaces:**
- `add_point(channel: int, x: float, y: float) -> None`
- `clear() -> None`
- `set_axes(x_label: str, y_label: str) -> None`
- `set_technique(technique: str) -> None` - configure the axes for a technique (`_TECHNIQUE_AXES`)
- `point_counts() -> dict[int, int]` - points held per channel, drawn yet or not

**Redraw budget.** A redraw runs on the GUI thread and holds the interpreter, so the engine thread reads nothing from the serial port while it lasts. The cost of a redraw must therefore not grow with the run, and the plot must not redraw back to back:
- `add_point` appends to growing numpy arrays (`_CurveBuffer`) and marks the channel; the render timer runs only while a channel is marked, so an idle plot tab costs nothing.
- On a time axis (`x_var == "time"`: CA, CP, OCP and the others) the plot item draws reduced (`_set_reduced_drawing`): clipped to the view, and one low/high pair per pixel column (`setDownsampling(auto=True, mode="peak")`, `autoDownsampleFactor` 1). The painter gets about two thousand points however long the run is, a one-sample spike stays visible, and zooming in shows every point. The setting is made on the plot item, which copies it onto every curve added to it. Sweeps (X is the potential, forward and back) and Nyquist plots are drawn in full; a time series whose X goes backwards falls back to full drawing.
- `_LiveCurve` gives the view the bounds of the data, not of the reduced curve pyqtgraph would use. The reduced curve ends half a pixel column inside the data, so a view that follows it moves again after every repaint and one data update costs several repaints.
- `_flush_dirty` brings the view range up to date before the paint (`scene().prepareForPaint()`); left to the paint event, the range change asks for a second full repaint.
- The wait before the next redraw is `REDRAW_PAUSE_FACTOR` (4) times what the last one cost, the hand-over of the data plus the repaint that followed (timed in `paintEvent`), between 33 ms and 2 s. The plot so takes at most about a fifth of the GUI thread: a slow screen gets fewer frames, the reader is never starved.

`tests/gui/test_live_plot_redraw_budget.py` checks each of these; `tests/engine/test_fast_ca_realtime.py` runs a 300 s chronoamperometry read at 0.005 s (60,000 points) from the simulated instrument through the real connection, engine thread and live plot, with every repaint holding the interpreter as long as it did on a laptop screen, and checks that the instrument is never stopped by a full receive buffer. `BodePlotWidget` still redraws its whole curves on a timer that always runs; EIS sends a few points a second at most, so it has not mattered there.

#### `controls.py`
**Purpose:** Control panels
**Key Classes:**
- `ConnectionPanel(QGroupBox)` - COM port box, Refresh, Connect/Disconnect, status and firmware labels
- `TechniquePanel(QGroupBox)` - preset row, technique list and the parameter form. `get_params()` leaves out an optional field that is empty; `param_problem()` gives the sentence for a wrong optional value, or None; `set_params(params, complete=True)`, used when a preset is loaded or an agent run is shown, also empties an optional field that `params` does not name and puts the CA range selection back to `auto` when `params` has no `range_mode` (presets saved before the field existed, and the built-in one), so the form never shows a value the configuration does not have
- `MeasurementControlPanel(QGroupBox)` - Start, Stop, Halt, Resume and the auto-save toggle
- `ElectrodeConfigPanel(QGroupBox)` / `ElectrodeWiringPanel(QGroupBox)` - the Setup row (pick, save, delete a named setup; no mode choice) and the one wiring table: sixteen rows, each an Enable box and an RE/CE position (1-16), with Select All / Select None, RE/CE = own position, and All to: position. The run's label is derived from the table with `wiring_mode_for`. `MainWindow._apply_pending_agent_settings` fills the table from an agent run when the run starts, together with the technique form

#### Other `gui` modules
- `parameter_form.py` - widget factory for parameter fields; picks the technique-aware current-range ladder (`current_ranges_for`: the mode-3 ladder for EIS, mode 2 for the rest) and the `bw_hz` list. `form_rows(technique, values)` lists the fields of a form, the defaults and then the optional parameters; `read_param_widgets` reads them and leaves an empty optional field out; `OPTIONAL_FIELDS` says for each optional parameter which rule of `scripts` checks it, whether it is a whole number and which other fields its rule reads (the samples per point read `t_interval`, so the field is checked again when that changes); `optional_param_problem(technique, params)` gives the sentence shown for a wrong optional value, the first one in the order of `optional_params`; `PARAM_TOOLTIPS` and `PARAM_PLACEHOLDERS` hold the help text of a field. Both forms (the Technique panel and `ParameterForm`, used by each sequence step) are built from these
- `optional_number_edit.py` - `OptionalNumberEdit(QLineEdit)`, a number field that may stay empty. `value()` is None when empty, a float rounded to six decimal places for a plain number (one comma is read as the decimal mark), and otherwise the text as typed, so that a wrong entry is refused by the caller's check and never read as empty; the field has a red border while its check names a problem. With `integer=True` (the samples per point) a whole number is returned as an `int` and a number with a fractional part as typed, not rounded; `refresh()` runs the check again when another field it depends on has changed
- `mains_switch.py` - `MainsSwitch`, the **Mains noise cancelling** drop-down of the Technique panel and the line below it. The form keeps the typed values; `cancel_mains` is applied when a run is built: `MainWindow._on_start_measurement` for **Start**, `SequenceRunner.from_sequence(mains_hz=...)` for a sequence and `tools._apply_mains` for the agent. The choice is stored as `mains_cancelling_hz` in the app settings (0 for Off; absent or unusable: 60 Hz, `app_settings.get_mains_cancelling_hz`). The agent's tools read it on their own thread through `MainWindow._mains_hz`, a plain value the GUI thread writes. When a run whose request gave `mains_hz` starts, `TechniqueConfig.mains_hz` carries it to the window, and the switch shows it (`show_run`); it counts for the next runs but is not stored
- `eis_plot_container.py` / `bode_widget.py` - Nyquist and Bode views; one container per live-plot tab
- `sequence_panel.py` / `sequence_step_widget.py` - the Sequence dock and its expandable step editor. `SequencePanel.step_problem()` names the first step with a wrong optional value (`Step N: ...`); Run and Save refuse while there is one
- `agent_dock.py` - `AgentDockPanel`, the in-app chat (streaming text, inline tool chips, inline figures, math rendered to images)
- `toggle_switch.py` / `workers.py` - the `ToggleSwitch` widget and `ConnectWorker`

### Module: `agent`

The concurrency model is specified in full under "Embedded Agent - Threading/Async Bridge" below; that section is normative.

- `bridge.py` - `run_on_gui` / `await_signal`, the Qt-to-asyncio marshaling primitives
- `engine_adapter.py` - `EngineAdapter`: builds `TechniqueConfig`s, awaits engine completion, and implements the device tools. `run_geis` and `run_cp` exist here for programmatic callers but are not tools. `build_technique_config` derives the internal wiring label from `re_ce_channels` with `wiring_mode_for` when the request gives a list and no label, so a per-electrode table always gets the per-electrode rules; an explicit label is used as given, and no list means position 15 for every channel, as before
- `setup_wiring.py` - electrode setups by name for the tools. `resolve_setup` (and `resolve_setup_key`, which also returns the key) replaces an `electrode_setup` argument (key or display name, any case; resolved by `electrode_presets.find_electrode_setup`) by the setup's `channels`, `re_ce_channels` and the label derived from them, narrowed to an explicit `channels` list when one is given; it refuses explicit `re_ce_channels` or `electrode_config_mode` alongside a setup, an unknown name (listing every name) and a channel the setup lacks. An input without the argument is returned unchanged. `list_setups` is the compact listing `device_status` adds. The setups come from a provider called on every request: `MainWindow` passes its `ElectrodePresetManager`, the default is the built-ins only
- `request_limits.py` - the potential and duration limits on agent run requests. `EngineAdapter.run_technique` calls `check_request` on the finished `TechniqueConfig` (defaults included), before any script exists, and returns `refusal_result` instead of starting the engine; nothing is clamped. Defaults: 1 V, the range `scripts._preamble` sets with `set_pot_range -1 1` (a test keeps the two equal), and no duration limit (`DEFAULT_MAX_DURATION_S = None`; the instrument has none and long runs are wanted). A person can set `agent_max_duration_s`; the time estimate is made only when one is set. The limits are read from `app_settings.json` (`agent_max_abs_potential_v`, `agent_max_duration_s`) at every request; the agent has no tool that writes them. A value that cannot be checked (NaN, text, a zero scan rate) is refused, never passed. Duration is estimated per technique: hold time per channel for CA, path length over scan rate for CV, steps over frequency for SWV, and for EIS a fit to six bench sweeps (see the module comment for its error). The checks cover only the agent: the GUI Start button and the sequencer do not go through the adapter
- `cell_switch.py` - `request_cell_switch`, the seam between the agent and whoever changes the solution in the cell. The handler builds a `CellSwitchRequest`, logs `cell_switch_requested` (through `SessionLog.note`), asks the `CellSwitchPrompt` to `present` it on the GUI thread (`run_on_gui`), and awaits a future that the prompt resolves with a `CellSwitchOutcome`; then it logs `cell_switch_resolved` and returns the generic record (`requested`, `performed`, `confirmation`, `waited_s`; `actuator` is `human` or, later, `robot`). Cancelling the turn (Stop) calls `withdraw` and logs `stopped`. It refuses while the engine runs. `AgentWorker._effective_system_prompt` appends `SYSTEM_PROMPT_RULE` only when this tool is registered, so a registry without it (the headless goal suite) keeps the prompt unchanged. The GUI prompt is `gui/cell_switch_banner.py`, a non-modal banner in the agent dock, so Stop stays reachable
- `memory_store.py` - `MemoryStore`, the memory notes in one folder: one Markdown file per note (`YYYYMMDD_HHMMSS_<title>.md`) with fixed headings (`SECTIONS`; goal, electrode setup, electrochemical setup, what was done and what was found are required). No Qt and no agent. `save` creates the file exclusively, so two sessions never write over each other; `list` reads every `.md` file, newest first, and skips a file it cannot read; `read` takes a bare file name only and refuses a name with a folder in it. Neither `list` nor `read` follows a link: `_plain_file_inside` rejects a symbolic link, a path that resolves outside the folder, and a file with more than one hard link. A line that starts with `#` inside a section the agent wrote is escaped (`_no_headings`), so only the store writes headings. A note with no `- Saved:` line is listed with `saved` empty and the file time as `modified`. Anything shaped like an API key is scrubbed before a note is written
- `memory_tools.py` - `save_memory`, `list_memories` and `read_memory` on top of the store. `save_memory` adds a section the program writes, not the agent: `runs_since_last_save` copies each `run_*`, `export_session` and `request_cell_switch` call from the session log since the last `memory_saved` event (which the handler logs through `SessionLog.note`): what was asked, the `params`, `electrode_config_mode` and `re_ce_channels` the result reports as used, exported paths, and how it ended. A finished run is "completed" with its point count and any overload, `quality_ok` false or `rerange_exhausted` flag beside it, never "ok"; JSON too long to list is left out whole, never cut. The handlers are async and do their file work in `asyncio.to_thread`, so a slow shared drive does not block the agent's loop. `list_memories` reports a folder that cannot be found as `folder_found: false` with a note, not as an empty list. The folder comes from `app_settings.get_agent_memory_dir` on every call. The dock's **Save chat to memory** button sends the fixed `SAVE_CHAT_MESSAGE` through the normal send path, so a save is an ordinary turn. `AgentWorker._effective_system_prompt` appends this module's `SYSTEM_PROMPT_RULE` only when the tools are registered, as for the cell switch. The goal suite does not register them
- `tools.py` - tool definitions, `ToolRegistry` and dispatch. `MEASUREMENT_TECHNIQUES` decides which `run_*` tools exist. Each `run_*` schema takes `channels`, `electrode_setup`, `re_ce_channels` and the legacy `electrode_config_mode` (described as one to leave out); none is required by the schema, and the handler refuses a request with neither `channels` nor `electrode_setup`. `build_registry(adapter, extra_tools, setups)` passes the setup provider to the run handlers and to `device_status`
- `agent_worker.py` - `AgentWorker(QThread)`, which runs its own asyncio loop and the streaming tool-use loop
- `ecsa_files.py` - gathers the CVs of several session files (one scan rate each) for `analyze_ecsa`: reads each file's `SCAN_RATE` from its stored method and groups the scans by the channel at the end of their names
- `range_status.py` - `ca_range_status`, the `range_status` block of a CA result: per channel, `range_runs` and `status_runs` (`[value, consecutive points]` in time order, so every point is covered without one entry per point), `ranges_seen` (name, underload level, maximum, points), `range_switches` (index, time, the two ranges, the current before and at the switch, `step_a`; each range is compared with the last known one, so a switch across points with no range, such as an averaged visit across a switch, counts once, with `unknown_points_before`) and `status_counts`; lists are capped at 40 runs and 20 switches, with a `_truncated` flag and the full counts. A run with no metadata gets only point counts and a note not to state a range. `EngineAdapter._summarize` adds it to every CA result
- `cv_currents.py` - per-channel current extremes, their potentials and a line fit for a CV or LSV run result, and the re-range hint for an overloaded CV or CA run: the next range up the low-speed list by value, capped at `scripts.LARGEST_SUGGESTED_RANGE` (1m, shared with SWV), else `rerange_exhausted`
- `vendor_analysis.py` - seven analysis tools over the vendored analysis code. `analyze_cv` reports the charge storage capacity as three labelled values (`csc_total_mc_per_cm2`, `csc_cathodic_mc_per_cm2`, `csc_anodic_mc_per_cm2`) and a note defining them, and drops the single unlabelled value the vendored summary holds; an open loop adds a note that the total covers the recorded part only
- `swv_analysis.py` - `analyze_swv`, a native square-wave peak analysis
- `mains_ripple.py` - `cv_mains_ripple(result)`: mains hum in a CV, looked for where sampling folds it to. The ripple index of `cv_noise` removes everything slower than a few points and so misses such a wave. Per channel: the real point time comes from the potentials and is checked against the arrival times (no verdict when they differ by more than 10%); the current is cut into windows of 32 to 128 points inside single sweeps; in each a degree-4 curve is taken off and the half-height at the folded frequency and a little beside it is measured; the median over the windows is used, so a current peak spoils a few windows only. A line is three times its surroundings or more; from 0.1% of the current span it is `elevated`, and then so is the channel. Tried at made-up frequencies in 280 saved CV files: none of 212 was `elevated`, 46 were `small` (about 1 nA)
- `mains_note.py` - `mains_note(ripple, params)`: the same in sentences, with the remedy for the run's own step and scan rate
- `preset_tools.py` - `save_preset` / `save_sequence` / `load_preset` / `load_sequence`. A preset or step may give `electrode_setup` instead of its wiring; the file stores the setup's key plus the wiring it gave, and the load tools look the setup up again (and report `electrode_setup`). `_store_re_ce` writes the RE/CE list unless it is the one the label fills in by itself, so a request such as `channels [4], re_ce_channels [4]` with no label (which runs under `external` at RE/CE 4, as it always has) is saved with RE/CE 4. A CA preset or step keeps `acquisition_frac` when it is given (the rounded value the script carries) and `samples_per_point` (as an integer, checked against the step's `t_interval`); the window's form shows it
- `mock_engine.py` - mock engine and mock connection with the same signals, for the no-hardware path
- `session_log.py` - `SessionLog`, one JSON Lines file per conversation under `~/.emstat_pico_mux16/agent_sessions/`. The worker writes every event from the agent thread and flushes each line; a lock guards the file. Before and after each tool call it reads `EngineAdapter.script_provenance()` (the connection's `scripts_sent` count and `last_script_digest`, set in `PicoConnection.send_script`), so a run's result line carries the digest of the script it sent. A tool result that carries `refused_by: "request_limits"` also writes a `limit_refused` event (tool, technique, each violation, the limits) right after its `tool_result` line. Every line is scrubbed of the registered API key and of anything shaped like `sk-ant-...`

**Tool surface: 27 tools** (5 `run_*`, 5 device tools, `export_session`, 7 vendored analysis tools, `analyze_swv`, 4 preset and sequence tools, `request_cell_switch`, 3 memory tools). The run surface is deliberately narrower than the generator registry: there is no `run_geis` (galvanostatic impedance is withdrawn) and no `run_cp` (the EmStat Pico has no galvanostat). `analyze_cp` remains, because chronopotentiometry data recorded on other instruments can still be analyzed.

Adding a technique to `MEASUREMENT_TECHNIQUES` is only half the change: `build_tool_defs()` returns a hand-written list and `build_registry` looks up `defs[f"run_{technique}"]`, so a name without its tool definition raises `KeyError` when the registry is built.

An earlier version also offered these tools through a Model Context Protocol (MCP) stdio server in a separate process; that server was removed. The tools are now offered over MCP from inside the running window instead (next section and `mcp_server.py`).

- `mcp_server.py` - `McpToolServer`: the lifecycle of an MCP server on streamable HTTP at `http://127.0.0.1:<port>/mcp` that serves the in-app registry as it is. The rest of the server is split by job: `mcp_protocol.py` (`build_mcp_server`: `list_tools` reads `registry.tool_defs` on every request, `call_tool` goes to the runner, the prompt), `mcp_calls.py` (`ToolCallRunner`: one call, from the driver lease to the logged result; it runs `tools.dispatch_tool`, so the tool definitions, the handlers, the limits and every refusal message have one source), `mcp_http.py` (`guarded_app`: path, access token, lost connections) and `mcp_guidance.py` (`build_instructions`, `READ_ONLY_TOOLS`, `MCP_CLIENT_NOTE`; no `mcp` import, so the window can use it without the package). The SDK's input-schema check is off (`validate_input=False`) so a call gets the handler's own answer, as in the dock. `build_instructions` gives the server instructions and the MCP prompt `chatstat_rules` from the in-app text: `"These tools run inside ChatStat, " + agent_worker.INSTRUMENT_GUIDE`, the cell-switch rule and `memory_tools.MEMORY_RULE_BODY` when those tools are registered, and `MCP_CLIENT_NOTE`. The in-app prompt is `"You are the embedded lab assistant inside " + INSTRUMENT_GUIDE`, byte for byte what it was. The GUI side is `gui/mcp_controls.py` (`McpServerControl`: the File menu action, the status-bar label, start and stop) and `gui/mcp_details_dialog.py`
- `driver_lease.py` - `DriverLease`, who drives the instrument: `"dock"` for the in-app agent's turn or `"mcp:<call id>"` for one MCP call. GUI thread only; `try_take` and `release` (a release by anyone but the holder is ignored)

### MCP server inside the window

- **Transport and thread.** uvicorn serves a plain ASGI app on a `threading.Thread` with its own asyncio loop (a selector loop: Windows' proactor loop can fail to report a connection a client reset, which left uvicorn waiting for it on shutdown), as the agent has its own loop in its `QThread`. `start()` binds the socket to 127.0.0.1 on the GUI thread first, so a port in use is an `OSError` the window shows, and port 0 gives the tests a free port. The SDK's `StreamableHTTPSessionManager` (stateful sessions, SSE responses) runs inside that loop. `stop()` first leaves the session manager's context, which ends every session (running calls are cancelled, their response streams close), then lets uvicorn shut down; with nothing left open it does so at once, without errors. The MCP Python SDK is pinned to 1.x (`mcp>=1.27,<2`): 2.0 replaced the low-level server API used here. `gui/mcp_controls.py` imports the server inside `try/except ImportError`, so the window opens without the packages and shows the menu item greyed.
- **Access.** `mcp_http.guarded_app` answers 404 off `/mcp` and 401 unless `Authorization` is `Bearer <token>` (the scheme name in any case, the token compared with `hmac.compare_digest`); the SDK's transport security then checks Host and Origin against 127.0.0.1 and localhost. The token (`mcp_server_token`, `secrets.token_urlsafe(32)`, made once per install so client configurations survive a restart) is registered with the session log as a secret and is never logged.
- **Threads.** The handlers are the in-app ones, which reach the GUI and the engine only through `bridge.run_on_gui`, `await_signal` and thread-safe engine calls (`abort`, `isRunning`), and which take the running asyncio loop from where they are called. They therefore run on the server's loop unchanged; this is the same single rule as for the agent thread below, with a second loop thread. The window state the lease needs (the lease itself, the dock's turn, a running sequence) is only read and written on the GUI thread.
- **One driver, both ways.** The window owns one `DriverLease`. `READ_ONLY_TOOLS` is `device_status`, `list_ports`, `list_memories`, `read_memory` and `ANALYSIS_TOOLS` (`load_session` and every `analyze_` tool): these read saved files only and run during a measurement. pyplot keeps one global figure state, so every analysis handler holds `vendor_analysis.PYPLOT_LOCK` for its whole call (taken in `_safe`); the dock's thread and the MCP thread then never draw at once. `dispatch_tool` runs the `ANALYSIS_TOOLS` handlers (`src/agent/analysis_names.py`) with `asyncio.to_thread`, so seconds of plotting, or a wait for the lock, never stall the asyncio loop that is waiting on a measurement, sending progress or handling Stop. For any other tool: an MCP call first tries the runner's `asyncio.Lock` (if it is held, another MCP call is running: refused at once, never queued, because a queued call could wait behind a cell switch for any length of time), then awaits `run_on_gui(MainWindow._mcp_take_driver)`, which in that ONE GUI-thread call refuses while the dock's agent is in a turn or holds the lease, while a sequence runs, while a run the person started with Start runs (`MainWindow._person_run_active`: the engine Start last started is running and the run does not carry `EngineAdapter.agent_run_active`; refused with `PERSON_RUN_MESSAGE`, so a client cannot stop the person's run with `abort_measurement`), or while another MCP call holds it, and otherwise takes the lease (if the status-label update after the take raises, the take is undone before the error leaves the call). The call holds both for its whole length and gives them back in `finally` (the give-back is posted to the GUI thread, never awaited, so it also runs while a cancellation unwinds or the GUI thread is busy stopping the server; a cancel or any other exception landing while the lease is being taken posts a give-back too, which the GUI thread runs after the take, and frees the lock). While the server runs, the dock's `AgentWorker` has a tool gate (`set_tool_gate`): before each tool it awaits `run_on_gui(MainWindow._dock_take_driver)`, which refuses with `MCP_DRIVING_MESSAGE` while an MCP call holds the lease and otherwise takes it for the dock until `agent_turn_done`. With the server off the gate is None and the worker calls `dispatch_tool` directly, as before. The dock's gate does not check for a person's run: the dock's agent works for the person at the window, and its `abort_measurement` stops a run the person started, as it always has. **Start** and the sequencer's Run (`SequencePanel.set_start_guard`) are refused with the same message while an MCP call holds the lease. Two measurements at once are still also prevented by the check in `EngineAdapter.run_technique` (`engine.isRunning()`, then `start_measurement` raising when busy); a start that loses that race restores the agent-run mark it found instead of clearing it, so the winning run still ends without the modal prompts.
- **Long calls.** The call runs as a task; while it runs, a progress notification goes out every 10 s when the client sent a progress token. A cancelled MCP request cancels the task, which takes the handlers' existing `CancelledError` path: `run_technique` aborts the engine, the cell switch withdraws its banner and logs `stopped`. `guarded_app` puts an `asyncio.Event` into each request's ASGI scope and sets it when the server receives `http.disconnect` for that request (or its response ends); the runner reads it through the SDK's request context and, when it fires mid-call, stops the call the same way and logs `CLIENT_GONE`. So a client killed mid-call (no session DELETE, no cancel message) leaves no measurement running and no banner up. `request_cell_switch` shows the same banner in the dock as for the in-app agent. The control asks before turning the server off or making a New Token while a call runs.
- **Log.** Every MCP call is written to the dock's `SessionLog` (`tool_call` and `tool_result`, `limit_refused` too) with `"source": "mcp"` and the client's `clientInfo.name` as `"client"`; ids start with `mcp-`. The runner also sets the context variable `session_log.CALL_SOURCE` for the call, and `SessionLog.note` adds it, so lines the tools write themselves (`cell_switch_requested`, `cell_switch_resolved`, `memory_saved`) are marked too. In-app lines carry no source and are unchanged. An MCP call opens the log if the dock has not (its `session_start` then has no model); the worker then writes one `in_app_agent_start` line with its model. `MainWindow.closeEvent` stops the server, then the worker, then ends the log (a no-op when the worker already ended it). `memory_tools.runs_since_last_save` marks MCP runs `(via mcp client <name>)`. With one driver at a time, the before-and-after script count that links a result line to a script digest can no longer be credited to the wrong call.

### Module: `vendor`

`vendor/electrochem_analysis/` is a READ-ONLY copy of the `analysis`, `dataloaders` and `utils` packages of a separate electrochemistry analysis library, with imports rewritten to the vendored path and matplotlib forced to the Agg backend. Its package docstring records the source and the copy. Fixes go into the library and are copied again, never edited in place.

## Data Flow

```
User selects technique + params + channels in the GUI
     |
MeasurementEngine.start_measurement()
     |
scripts.generate() -> MethodSCRIPT lines
     |
PicoConnection.send_script() -> serial UART
     |
Device streams data packets (P...\n lines)
     |
PacketParser.parse_packet() -> DataPoint (values, overload flag, current range, status)
     |
Qt signal: data_point_ready(DataPoint)
     |
LivePlotWidget.add_point() + MeasurementResult buffer
     |
At each loop boundary -> IncrementalCSVWriter.flush_points() [if auto-save is on]
     |
On completion -> exporters write CSV / .pssession (CSV already on disk if auto-saved)
```

## Design Patterns

### Pattern: Signal-driven data pipeline
**Where used:** engine-to-GUI communication
**Why:** Qt signals are thread-safe and decouple the serial I/O thread from the GUI thread. The engine never touches GUI objects directly.
**Limit:** the two threads still share one interpreter lock. Work on the GUI thread that grows with the number of points (a full redraw, a copy of the data) takes reading time from the engine thread; when the reader falls about 65 kB behind, flow control stops the instrument and the data get gaps (status bit "timing not met"). Per-point and per-redraw work on either thread must cost the same at the end of a run as at its start. Outside CA, the time of a data point is the time its line was read (`time.monotonic()` in the engine), not the time the instrument sampled it.

### Pattern: Script template composition
**Where used:** technique script generation
**Why:** MethodSCRIPT requires a specific command order (GPIO configuration, channel selection, `cell_on`, measurement loop, `on_finished`). Templates keep that structure while allowing parameters.

### Pattern: Preset sequencer
**Goal:** stack saved presets as steps in the Sequence dock and run them back to back on the multiplexer, like the script window of the vendor's program.

**Decisions:**
- **Preset schema unchanged.** `Preset` already carries `channels`, `electrode_config_mode` (external, on_board, manual) and `re_ce_channels` (the manual pairing).
- **Presets live outside the repository and are imported through the preset list.** The last entry of the preset list, "Import preset file...", opens a file dialog; the chosen file is remembered and loaded on the next launch. The on-disk format is JSON under a custom extension with a versioned wrapper (`format`, `version`), so the loader can evolve.
- **Sequences live in a separate file** (`*.mux16seq`). Each step embeds its resolved configuration when it is added, so a sequence file works on its own and does not change when a preset is edited later.
- **The runner reuses the engine, not a new execution path.** `SequenceRunner` chains `engine.start_measurement` calls, advances on `measurement_finished`, and gates on `isRunning()`, so the one-run-at-a-time rule holds. The export prompt is suppressed in sequence mode, and auto-save stays opt-in through the same toggle as single runs. Each auto-saving entry, repeats included, writes into its own `<export_dir>/<stamp>_sequence/stepNN_<technique>/` folder, and each auto-saved step also gets its `.pssession`. Steps that did not auto-save are kept and offered for saving from one terminal hook (`sequence_stopped`, which fires on finish, stop and error) with the same `stepNN_<technique>` layout.

**Why not one device-side script for the whole sequence?** MethodSCRIPT can loop a single technique but cannot chain different techniques with per-step electrode modes. Orchestrating on the host, one script per step, keeps every step a normal, validated `TechniqueConfig` run and reuses all parsing and export code.

**Constraint:** wiring validation raises in `TechniqueConfig.__post_init__`, so the whole queue is validated before the first step starts.

### Error Handling Strategy
- Serial errors: caught in the engine thread, emitted as `measurement_error`, followed by an automatic disconnect
- Auto-save after an error: when a run ends in a device error, a serial error or an unexpected one, the engine turns the cell off, writes the points read so far and closes the files (`_close_auto_save_after_error`), and only then emits `measurement_error`. A failure to save there is logged and does not replace the run's own error
- Script errors: the device returns error codes, which are parsed and shown in the status bar
- Multiplexer errors: channel numbers (1-16) are validated before script generation
- Safety: `on_finished: cell_off` in every generated script protects the cell on abort

## Technology Stack

### Core Technologies
- **Language:** Python 3.10+
- **GUI:** PyQt6 + pyqtgraph
- **Serial:** pyserial
- **Data:** numpy, dataclasses
- **Testing:** pytest

### Key Dependencies
```
pyserial>=3.5
PyQt6>=6.5,<6.11        # 6.11.x wheels ship no ICU; every Qt import fails
pyqtgraph>=0.13
numpy>=1.21

anthropic>=0.109        # embedded agent
mcp>=1.27,<2            # MCP server inside the window (1.x low-level API)
uvicorn>=0.30

pandas>=2.0             # vendored analysis
scipy>=1.10
matplotlib>=3.7
```
The PyQt6 upper bound is load-bearing; `requirements.txt` documents the failure mode it prevents, and `requirements-lock.txt` records the tested set.

---

## Embedded Agent - Threading/Async Bridge

Three independent execution contexts interact through exactly one discipline.

**Contexts**
- GUI thread - owns the Qt widgets, the `MeasurementEngine` object, the `PicoConnection` and all pyqtgraph plots. NEVER block it. NEVER touch serial here.
- Engine thread - the `MeasurementEngine(QThread)`. Owns serial I/O. Communicates outward ONLY through its Qt signals.
- Agent thread - `AgentWorker(QThread)`, which in `run()` creates and runs its OWN asyncio event loop (`asyncio.new_event_loop()` / `loop.run_until_complete(...)`). The streaming tool-use loop lives here. It NEVER touches a Qt widget, the engine or the connection directly.

**The single rule:** the agent thread touches the engine and the GUI only by marshaling onto the GUI thread, and it awaits engine completion through a thread-safe future resolved by a one-shot connection on the GUI thread.

Every tool that drives hardware follows this sequence (implemented once in `bridge.py` and `engine_adapter.py`, reused by all tools):
1. The tool handler runs INSIDE the agent thread's asyncio loop (it is an `async def`).
2. It builds a `TechniqueConfig` (pure data, safe on any thread) and checks it against the request limits; an over-limit request is refused here and goes no further.
3. To start the measurement it calls `await run_on_gui(fn)`, where `fn` is a zero-argument callable executed on the GUI thread, marshaled through a GUI-thread QObject and `QMetaObject.invokeMethod(..., Qt.QueuedConnection)`. On the GUI thread, `fn`:
   a. checks `engine.isRunning()`; if the engine is busy, it reports "engine busy" back (the tool returns an error result and does not raise);
   b. connects ONE-SHOT slots to `measurement_finished` and `measurement_error` (and optionally `channel_changed` / `data_point_ready` for progress) that resolve a `concurrent.futures.Future`;
   c. calls `engine.start_measurement(connection, config)` on the SAME engine instance the plots are wired to, so the plots animate with no separate render path;
   d. returns immediately.
4. Back in the asyncio loop, the tool runs `result = await asyncio.wrap_future(future)`. The GUI is not blocked; the agent loop only suspends this coroutine until the signal fires.
5. The one-shot slots (GUI thread) set the future's result (`MeasurementResult` or an error string) and disconnect themselves, so they never fire for the next run.
6. The tool returns a compact text/JSON summary (channels, point counts, key metrics) to the model; large arrays are NOT put into the model context.

**Streaming out:** the agent loop emits Qt signals (`agent_text_delta(str)`, `tool_call_started(dict)`, `tool_call_finished(dict)`, `tool_call_error(dict)`, `agent_turn_done()`) through a QObject bridge; the dock's slots run on the GUI thread and update the chat, the tool chips and the figures. The agent thread NEVER calls a widget method.

**Stop:** the dock's Stop button cancels the current turn (not the worker thread) and aborts the measurement that turn started; the conversation can continue. Closing the application stops the thread. Once a stop is requested (`request_stop`), the worker starts no further tool and makes no follow-up request; `scripts/agent_goal_suite.py` uses this, through a directly connected `tool_call_started` slot, to end a session at its tool-call limit.

**Why this design:** running the async client in the GUI thread's event loop would need an extra integration library and risks blocking on serial-bound awaits; running tools that wait on the engine thread would deadlock signal delivery. One asyncio loop in a worker QThread, with completion bridged through futures, keeps the GUI responsive and reuses the existing engine and plot wiring untouched.

**Mock parity:** `MockMeasurementEngine` exposes the same signal set and `start_measurement(conn, cfg)`; it emits a short synthetic `DataPoint` stream and then `measurement_finished` on a QTimer, so the bridge, the tools, the plots and the smoke scripts exercise the real code path with no hardware.
