# Hardware check: mains hum in a cyclic voltammogram

A one-minute bench check of the measuring share of a CV (`acquisition_frac`, or `mains_hz` in the agent's `run_cv`). It has run only in tests so far.

## What it checks

A CV point takes `e_step` / `scan_rate`: 48.4 ms for 5 mV at 100 mV/s. Sampled that slowly, 60 Hz mains pickup shows as a slow wave, here at 2.05 Hz, one crest every 49 mV. The instrument measures during a share of each point, 0.25 by default, which is 0.65 of a mains cycle here and leaves about 44% of the hum. With a share of 0.386 it should measure for one whole cycle, and the hum should be gone.

The number behind that, 0.893 (the part of the asked measuring time that is really measured), was found with chronoamperometry. This check shows whether it holds for a CV.

## Setup

1. Use the cell and the leads that showed the ripple, one channel. A dry electrode works too, if the first run shows a ripple.
2. Laptop **on its charger**: it is a strong source of hum, and the check needs hum.
3. Do not touch or move the leads between the runs.

## The runs

Four CVs of about 10 s each, one after the other. The same in all four: 0 to 0.5 and back to 0 V, `e_step` 0.005 V, `scan_rate` 0.1 V/s, 1 scan, and the current range and bandwidth of the CVs that showed the ripple.

| Run | Share | In the window | Through the agent |
|---|---|---|---|
| A1 | default | **Measuring share** empty | `run_cv` without `mains_hz` |
| B1 | 0.386 | **Mains** button, 60 Hz | `run_cv` with `mains_hz=60` |
| A2 | default | field emptied | as A1 |
| B2 | 0.386 | **Mains** button, 60 Hz | as B1 |

The agent's result gives the numbers, so the agent is the quicker way. A request that does it all:

> Run four CVs on channel 1, one after the other: 0 to 0.5 to 0 V, e_step 0.005, scan_rate 0.1, 1 scan, range 63u, bw_hz 10. Runs 2 and 4 with mains_hz=60, runs 1 and 3 without. Give me ripple_a, background_a and verdict of the 60 Hz line for each run.

At 50 Hz mains use `mains_hz=50` (share 0.4632) and read the 50 Hz line.

## What to look at

`noise.<channel>.mains.60` in each result: `ripple_a` is the half-height of the wave, `background_a` the same measured beside it.

- [ ] **A1 and A2 say `elevated`** and agree within a factor of about 2. If they do not find hum, there is nothing to remove: bring the charger's cable closer to the leads and start again.
- [ ] **B1 and B2: `ripple_a` is less than a fifth of A1 and A2.** The verdict should be `not_found` or `small`. This is the pass.
- [ ] **No run says `not_judged` with the reason `point_rate`.** That would mean the instrument did not keep its sample times with the larger share.
- [ ] **On the plot** the wave of A is gone in B.

## If the hum is smaller but still there

The real measuring time of a CV is then not 0.893 of the share. Run the same CV with `acquisition_frac` 0.32, 0.35, 0.42 and 0.45 and find the share with the smallest `ripple_a`. The factor is 1 / (60 x 0.04835 x that share). Put it in `REAL_ACQUISITION_SHARE` (`src/techniques/mains.py`); if it differs from the one for chronoamperometry, the two need a number each.

## What else changes

With a larger share the instrument starts measuring earlier in each step, when more of the charging current is still flowing. Between two CVs with different shares, compare no peak currents, charges or capacitances. Note the size of the difference between A and B in a part of the curve without a peak: it says how much this matters for the cell.
