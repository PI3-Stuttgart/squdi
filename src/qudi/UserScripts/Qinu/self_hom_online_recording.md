# Self-HOM online recording

`UserScripts/Qinu/self_hom_two_pulse.py` keeps the existing optical/CRC sequence
and adds a TimeTagger `CustomMeasurement`. No extra hardware connections or
pulse sequence changes are required. Restart Qudi to load the updated logic.

## Recording switches (top of the measurement script)

- `SAVE_ONLINE_PAIRS = True`: write `hom_pairs/<block>.npz` plus a JSON manifest.
- `SAVE_RAW_CLICKS = False`: no raw TimeTagger files by default. Set True to
  record the original channels 1/3 plus reference/begin/end markers alongside
  the online measurement. Both switches may be True. At least one must be True.
- `SAVE_PROGRESS_TRACE = False`: retain attempt totals/queue summaries without
  saving the large per-attempt progress-TTL trace. Set True if needed for diagnosis.
- `CONTINUE_AFTER_INVALID_PAIR_BLOCK = True`: an isolated TimeTagger stream
  error invalidates that entire block, saves its diagnostics, and continues
  with fresh attempt assignment in the next block. The analysis excludes it.
  `MAX_CONSECUTIVE_INVALID_PAIR_BLOCKS = 3` stops persistent stream failures;
  set continuation False for immediate stop. Buffer limits, malformed markers,
  disk failures and other structural errors still stop immediately.
- `PAIR_MAX_ATTEMPT_OFFSET = 20`: save pairs with both signs through +/-20 attempts.
- `PAIR_ARRIVAL_RANGE_NS = (0.,800.)`: broad arrival range relative to the reference.
- `PAIR_HISTOGRAM_BIN_NS = .2`: bin width for the two saved singles histograms.
- `PAIR_MAX_CLICKS_PER_ATTEMPT = 256`, `PAIR_MAX_RECORDS_PER_BLOCK = 2_000_000`:
  explicit safety limits. Exceeding either invalidates the block and raises an
  error when the acquisition closes. Data are never silently truncated to fit.

The broad arrival range and offset range are acquisition limits, not final
analysis cuts. Photons beyond the arrival range and pairs beyond the attempt
range cannot be recovered without raw recording. Each block resets the matcher;
there are no pairs across acquisition-block boundaries, matching the old analysis.

## Stored information

The `pairs` array has four int64 columns: `a_shot`, `b_shot`, `a_delay_ps`,
`b_delay_ps`. Both individual arrival times are relative to the same-attempt
reference, before any detector correction or fitted-origin subtraction. Every
qualifying cross-detector pair is retained, including all multiple-click pairings.
Cross-CRC candidates are retained; the analysis decides whether to exclude them.
Pairs contain no E/M/L labels, fluorescence cut or aligned-time cut.

`arrival_counts` contains two single-photon histograms over the recorded arrival
range; `arrival_edges_ps` defines the bins. Histograms include isolated clicks,
zero-click attempts remain in the attempt exposure, and complete attempts with
exactly one reference are required. Metadata records exposure, channels, CRC
interval, sweep/power, sequence settings and safety limits. The engine reads all
requested attempts, including empty ones, and ignores the trailing attempts after
the configured target, as the raw converter does.
Stream-error diagnostics include the actual event types, first affected channel,
timestamp, reported missed-event count (when available), and completed attempts.
The old generic error message does not establish which kind of loss occurred.

Files are uncompressed NPZ arrays to avoid compression pauses. A temporary file
is atomically renamed only after closing. An interrupted/error block is marked
ineligible and is excluded by the new notebook. TimeTagger overflow/error events,
nonmonotonic tags, missing/nested markers and duplicate references invalidate the
block. A leading/trailing incomplete attempt is never counted as a full attempt.
A missing requested final attempt prevents successful publication.

## Analysis

The TimeTagger callback object is retained across acquisition blocks. Each block
stops it, detaches the data for saving, and replaces only the data buffer before
restarting. Closing the histogram session explicitly stops/releases the object
and breaks the vendor Python mutex back-reference. This avoids repeated native
callback construction and delayed cyclic destruction during subsequent blocks.
Before a scheduled long pause, the Self-HOM script fully releases the stopped
custom recorder. Resuming creates a new native recorder before acquiring the
next block. This removes the new callback from the driver during the idle wait;
it is a mitigation for the observed reconnect crash, not a confirmed driver fix.

Use `jupyternotebooks/Qinu_stuff/self_hom_online_analysis.ipynb` and point DATA_DIR
at the NEW run containing `hom_pairs`. The old raw-data notebook is unchanged.
Load the completed compact blocks once, then change gates/pair cuts in the fast
selection cell. Arrival fits use the saved histogram grid; fit results are cached.
The notebook shows decay/arrival histograms, the normalized pulse-index bar plot,
the contrast-versus-cut scan, aligned coincidence histograms, and 100-sweep plots.
The same acceptance assumptions and factor-of-two DISPLAY correction as the old
notebook are retained. No new background subtraction or forced side matching is
introduced. Currently the notebook requires matched spacing (three E/M/L peaks);
other acquisition modes can still be recorded and their compact data retained.

Pair records do NOT preserve isolated click times, absolute attempt timestamps,
or arbitrary third-order/higher-order analyses. Singles-histogram binning cannot
be undone. Live processing still uses the computer CPU, not the TimeTagger FPGA.
Do not narrow the recording range to a final HOM cut if later cut changes matter.

## Validation performed without starting acquisition

Synthetic streams test every cross-detector pairing, empty attempts, random
callback boundaries, multiple photons, offsets/CRC selection, buffer failures,
reference errors, extra attempts and early interruption. The same selection
matches the old offline pair collector.

One existing 10-million-attempt raw block (30.5 million tags) was replayed through
the new engine in approximately 3 seconds on this computer, producing 3,122 broad
candidate pairs. Both 2-22 ns and 5-15 ns fluorescence selections agreed exactly
with the old offline collector. The pair archive including histograms was about
187 kB; the old marker-heavy compact archive was about 115 MB. This is a replay
benchmark, not a measured hardware duty-cycle guarantee. Results/plots are in
`tmp/hom_online_validation`. No source raw data were altered.

Native virtual-tagger construction could not be validated here because this
installation has no available virtual-tagger license. The adapter follows the
installed CustomMeasurement example and its lifecycle is tested with a mock.
For the first short real run, enable both online pairs and raw recording and
compare before relying exclusively on compact recordings.
