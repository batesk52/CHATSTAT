# Hardware check: CA current range and status per point

A bench check of two features that have run only in tests so far:

1. Each chronoamperometry (CA) point now records the current range the instrument measured it on and the status it sent with it (CSV columns `current_range` and `current_status`, the `.pssession` curve, and the `range_status` block of the agent's `run_ca` result).
2. CA has a **Range selection** option (`range_mode`): `auto`, the default and the behaviour of every earlier version, or `fixed`, which holds one range for the whole run.

It takes about 10 minutes and needs one resistor. Nothing in it changes a measurement protocol: it only checks what the software records and sends.

## Why a resistor of a few megaohm

At 0.25 V, the currents that matter here are 50 to 150 nA. That range holds the underload levels of two EmStat Pico ranges (MethodSCRIPT manual v1.8, Table 38): 95.6 nA for range index 2 ("3.91 uA") and 191 nA for index 3 ("7.81 uA"). Under its underload level a range sets status bit 4, and an autoranging run may then move to a smaller range. A step in a CA trace at such a move is what this check is about.

| Resistor | Current at 0.25 V | Where it sits |
|---|---|---|
| **3.3 Mohm** (the one to use) | 75.8 nA | under 95.6 nA (index 2 underload) and under 191 nA (index 3) |
| 1.5 Mohm (optional second) | 167 nA | above 95.6 nA, under 191 nA |

A 1% metal-film resistor is fine. The resistors of the vendor test cell (1 to 8.66 kohm) draw far too much current at 0.25 V for this check.

## Setup

1. Connect the resistor between the working electrode lead of one channel and the reference and counter leads, with the reference and counter tied together at the resistor, as for a two-electrode cell. Use the RE/CE position you normally use (for example position 15, the external reference and counter). Write down the channel and the position.
2. Start ChatStat with this version, connect, and pick that wiring in the Electrode Configuration table.
3. Technique **CA**. Parameters for both runs: E DC 0.25 V, t interval 0.1 s, t run 30 s, t equilibration 0, current range `2u`, the Max Bandwidth you use for real reads.
4. Tick **Auto-save CSV during measurement**, so each run also keeps `_script.mscr`, the script sent to the instrument.

## The runs

Run each one once, with nothing else changed between them.

| Run | Range selection | Expected script line (in `_script.mscr`) |
|---|---|---|
| A | `auto` | `set_autoranging 100n 2u` |
| B | `fixed` | `set_autoranging 2u 2u` |

Through the agent or an MCP client, the same runs are `run_ca` with `range_mode` left out (or `"auto"`) and with `range_mode: "fixed"`.

## What to look at

Open each run's `chNN.csv`. Below the `#` header lines (one of them, `# Reading metadata: ...`, explains the two columns) the last two columns are `current_range` and `current_status`.

- [ ] **Both columns are filled on every row of both runs.** A blank cell means the instrument sent no range or no status with that point. Every row blank means the parse did not work on this firmware: stop and report it.
- [ ] **Run B: one `current_range` value on every row.** Write down which index it is. With `2u` the instrument chooses the range itself; index 2 or index 3 are the likely answers, and the check finds out which.
- [ ] **Run B: `current_status` is 4 (underload) on every row** if the current (about 76 nA) is under that range's underload level, which it is for both index 2 and index 3. Any 2 (overload) means the range is too small for the current.
- [ ] **Run A: note every change of `current_range`.** For each change, write down the row, the index before and after, and the `current` value just before and just after. Expected: the run starts on the same index as run B and moves to a smaller index (1, "1.95 uA") early, then stays there. Status 4 on the rows before the move and 0 after it is the expected pattern.
- [ ] **Compare the settled current of A and B.** Take the median of the last half of each run. Each should be close to 0.25 V / R (75.8 nA for 3.3 Mohm); write down both and their difference.
- [ ] **Status 1 (timing not met) or 8 (overload warning)** should not appear in this check. Note any row that has one.
- [ ] **The `.pssession` files open in PSTrace and plot as before.** The current readings in them now carry real codes instead of the same code on every point; this has not yet been tried in PSTrace on a file ChatStat wrote. If PSTrace refuses a file, keep it and report it.
- [ ] **Through the agent (optional).** Call `run_ca` for run A and run B as above. In the result, `range_status` for the channel should give the same picture as the CSV: `range_runs` (index and number of points, in time order), `range_switches` (with `step_a`, the current step across each switch) and `status_counts`.

Optional, with the 1.5 Mohm resistor: repeat runs A and B. At 167 nA the current is above index 2's underload level and under index 3's, so the expected picture is a start on index 3 with status 4 and, in run A, a move to index 2.

## What the results decide

- If run A shows a step at a range switch and run B, on one range, shows none, the steps in autoranged reads come from the range switch, and `fixed` removes them.
- If run B holds index 3 at `2u`, a fixed `2u` read measures 50 to 150 nA at under 4% of that range's span (status 4 on every point). Whether that resolution is good enough for a given read is a decision for the person running it, not for this check.
- If both runs read the same settled current within the noise, the range used does not bias a steady current of this size on this instrument.

## Background

- Status bits (manual v1.8, Table 4): 1 timing not met, 2 overload (above 95% of the converter span), 4 underload (under 4%), 8 overload warning (above 80%); they can add up (5 is timing not met plus underload). 0 is OK.
- Range index: Table 38 (low speed mode, the mode CA runs in) lists indexes 0x0 to 0xB; `src/comms/reading_metadata.py` holds the table with each range's underload level and maximum.
- In the `.pssession` file each current reading's `C` and `S` are PSTrace's own codes (PalmSens's range number minus one, and one status per reading). The instrument's own values are in two extra fields of each curve, `CurrentRangeIds` and `CurrentStatusBits`, which PSTrace ignores.
- `fixed` writes `set_autoranging {cr} {cr}`: equal minimum and maximum disable autoranging (manual v1.8, section 14.13.5). It is the only line that differs from `auto`, so runs A and B differ in that one thing.
