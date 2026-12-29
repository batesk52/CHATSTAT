# Hardware check: Mains noise cancelling

A bench check of a few minutes. CA with 50 samples at 0.1 s has run on the instrument, and so has the SWV check below, once, with 60 Hz mains. The CV check has not run with the settings the switch now uses.

## Setup

1. One electrode in plain buffer, one channel. No analyte: any wave is then easy to see, and none is hidden by a peak.
2. Laptop **on its charger**. It is a strong source of hum, and the check needs hum.
3. Do not touch or move the leads between the runs.

## CV: whole mains cycles in every step

At 5 mV and 100 mV/s a point comes every 48.4 ms, and 60 Hz shows as a slow wave at 2.05 Hz, one crest every 49 mV. With the switch on, the instrument measures one whole cycle, 16.7 ms, in every step (**Measuring share** 0.386), and the wave should be gone. Step, scan rate and ranging stay as they are.

Four CVs, one after the other: 0 to 0.5 and back to 0 V, **E step** 0.005 V, **Scan rate** 0.1 V/s, 1 scan, range 2 uA, bandwidth 400 Hz. Switch off for runs 1 and 3, 60 Hz for runs 2 and 4. Through the agent:

> Run four CVs on channel 1, one after the other: 0 to 0.5 to 0 V, e_step 0.005, scan_rate 0.1, 1 scan, range 2u, bw_hz 400. Runs 2 and 4 with mains_hz=60, runs 1 and 3 with mains_hz=0. Export all four and tell me the files, the verdict and size of the 60 Hz line and any overloaded points.

- [ ] Runs 1 and 3 say `elevated` for 60 Hz and agree within a factor of about 2. If they do not find hum, there is nothing to remove: bring the charger's cable closer to the leads and start again.
- [ ] Runs 2 and 4 show no wave on the plot, and their 60 Hz line is `not_found` or `small`.
- [ ] **Look at the curve itself, not only at the verdict.** The verdict looks at the places where 60 Hz and 50 Hz show and nowhere else. Take a smooth line off runs 2 and 4 and look at what is left: no ripple of any other spacing, no step where the current range changes.
- [ ] Runs 2 and 4 have the shape of runs 1 and 3: the upward sweep lies above the downward one everywhere, and the flat parts have the same height.
- [ ] No run overloads, and the points are as many as in runs 1 and 3.

The share makes the instrument measure from earlier in each step. If the flat parts of runs 2 and 4 are higher, that is charging current, and the difference says how much this matters for the cell.

Averaging many small, fast steps was tried first and does not work for a CV: the hum went, but a ripple of 22 to 49 nA every 34 mV came in its place.

## SWV: a frequency that cancels

The net current is the difference of the two halves of a pulse. At 30 Hz each half lasts one cycle of 60 Hz, so both hold the same hum. At 25 Hz it is 1.2 cycles, and hum stays.

Four SWVs, one after the other, the same in everything but the frequency: 25, 30, 25 and 30 Hz.

- [ ] The point-to-point scatter of the 30 Hz runs is clearly smaller than that of the 25 Hz runs, in both pairs.
- [ ] If it is, repeat one pair with the analyte: the peak height changes with the frequency, and a calibration made at 25 Hz does not hold at 30 Hz.

With 50 Hz mains, use 25 Hz as the frequency that cancels and 30 Hz as the one that does not.

## CA (MUX-Alternating)

Two runs of 30 s on two channels, t interval 1 s, switch off and then on.

- [ ] The run with the switch on scatters less from round to round, and the rounds still come every second.
