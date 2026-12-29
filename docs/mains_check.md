# Hardware check: Mains noise cancelling

A bench check of a few minutes. CA with 50 samples at 0.1 s has run on the instrument. So have the CV and SWV checks below, once, with 60 Hz mains: the wave was gone from the CVs, but changes of the current range left false steps of up to 0.3 uA in them. The switch now holds the range, and that part has not run yet.

## Setup

1. One electrode in plain buffer, one channel. No analyte: any wave is then easy to see, and none is hidden by a peak.
2. Laptop **on its charger**. It is a strong source of hum, and the check needs hum.
3. Do not touch or move the leads between the runs.

## CV: sampling and averaging

At 5 mV and 100 mV/s a point comes every 48.4 ms, and 60 Hz shows as a slow wave at 2.05 Hz, one crest every 49 mV. With the switch on, every point is the mean of 9 samples over three whole mains cycles, and the wave should be gone.

Four CVs, one after the other: 0 to 0.5 and back to 0 V, **E step** 0.005 V, **Scan rate** 0.1 V/s, 1 scan, range 2 uA, bandwidth 400 Hz. Switch off for runs 1 and 3, 60 Hz for runs 2 and 4. Through the agent:

> Run four CVs on channel 1, one after the other: 0 to 0.5 to 0 V, e_step 0.005, scan_rate 0.1, 1 scan, range 2u, bw_hz 400. Runs 2 and 4 with mains_hz=60, runs 1 and 3 with mains_hz=0. Export all four and tell me the files, the verdict and size of the 60 Hz line, any late samples and any overloaded points.

- [ ] Runs 1 and 3 say `elevated` for 60 Hz and agree within a factor of about 2. If they do not find hum, there is nothing to remove: bring the charger's cable closer to the leads and start again.
- [ ] Runs 2 and 4 show no wave on the plot. Their verdict is `averaged_out`, which only says how the run was set up: look at the curve, and compare its scatter about a smooth line with runs 1 and 3.
- [ ] Runs 2 and 4 show no step, and their files give one current range on every point. In runs 1 and 3 the range may change.
- [ ] No run overloads. With the range held a larger current cannot be measured: take the next larger range for all four then.
- [ ] Runs 2 and 4 report no `samples_late`. Late samples mean that the instrument did not keep up; the cycles are then not whole.
- [ ] The potentials of runs 2 and 4 are 4.8 mV apart, as in runs 1 and 3.

Then compare the height of the flat parts of the curves: the averaged runs hold more of the charging current. The difference says how much this matters for the cell.

## SWV: a frequency that cancels

The net current is the difference of the two halves of a pulse. At 30 Hz each half lasts one cycle of 60 Hz, so both hold the same hum. At 25 Hz it is 1.2 cycles, and hum stays.

Four SWVs, one after the other, the same in everything but the frequency: 25, 30, 25 and 30 Hz.

- [ ] The point-to-point scatter of the 30 Hz runs is clearly smaller than that of the 25 Hz runs, in both pairs.
- [ ] If it is, repeat one pair with the analyte: the peak height changes with the frequency, and a calibration made at 25 Hz does not hold at 30 Hz.

With 50 Hz mains, use 25 Hz as the frequency that cancels and 30 Hz as the one that does not.

## CA (MUX-Alternating)

Two runs of 30 s on two channels, t interval 1 s, switch off and then on.

- [ ] The run with the switch on scatters less from round to round, and the rounds still come every second.
