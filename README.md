# GoPro time-lapse processing pipeline

**Project checkpoint — 13 December 2026 | Renderer v7**

A Docker-based, configuration-driven Python pipeline that converts GoPro JPEG time-lapse recordings into individual MP4 videos. It indexes metadata in SQLite, detects recording boundaries, supports human-reviewed merges, resolves dates where evidence permits, analyzes photographs, applies conservative exposure and color adjustments, and encodes with NVIDIA NVENC. Originals are never intentionally modified. The current implementation is a working local project, not yet a packaged open-source release.

## Quick start: existing collection

Inside the existing container:

```bash
cd /workspace
python3 timelapse.py render --dry-run
time python3 timelapse.py render
```

The unified CLI defaults to the final profile and selects every logical sequence when `--sequence` is omitted. Production output is `/output/final` (`E:\us_trip\1part\output\final` on the host). To save a log:

```bash
set -o pipefail
time python3 timelapse.py render 2>&1 | tee /metadata/render-$(date +%Y%m%d-%H%M%S).log
```

Do not rerun indexing, grouping or merging merely to render the existing collection. They can change derived state. Existing output files cause rendering to stop rather than being silently overwritten. Automatic resume is not implemented. See Recovery below.

## 1. Environment and layout

Validated host: Windows 11, Docker Desktop with WSL2, Intel Core i7-10700 (8 cores/16 threads), 32 GB RAM, NVIDIA RTX 3070 (8 GB). Container: Ubuntu 24.04, Python 3.12, FFmpeg with NVENC, ExifTool, SQLite, Pillow, NumPy, OpenCV, PyYAML. Optional experimental orientation inference uses PyTorch CUDA 12.8 and OpenCLIP in `/opt/venv`. The production renderer does not require the AI model.

```text
E:\us_trip\1part\
  originals/                 # /input, read-only
    DCIM/100GOPRO/ ...
  metadata/                  # /metadata, persistent SQLite and manifests
  output/                    # /output, final videos and benchmarks
  previews/                  # /previews, contact sheets and preview videos
  workspace/                 # /workspace
    Dockerfile
    compose.yaml
    .dockerignore
    config.yaml
    timelapse.py
    README.md
    scripts/
      scan.py
      group.py
      contact_sheets.py
      review.py
      merge.py
      dates.py
      analyze.py
      exposure.py
      render.py              # installed copy of render_v7.py
      orient.py              # optional experiment; not used in production
```

The Compose service is `processor`, image `timelapse-processor:1.0`, with `gpus: all`, 12 logical CPUs, 20 GB memory limit, 2 GB shared memory and a persistent `model-cache:/models` volume. The host folders are bind-mounted as shown above. The original mount must remain read-only.

From PowerShell in the workspace directory:

```powershell
docker compose build
docker compose run --rm processor
```

Inside the container, verify dependencies and GPU:

```bash
nvidia-smi
ffmpeg -hide_banner -encoders | grep nvenc
exiftool -ver
python3 -c 'import cv2, PIL, numpy, yaml, sqlite3; print(cv2.__version__)'
findmnt /input
```

For another terminal in an already running container, use `docker ps` and `docker exec -it <container_id> bash` on the host. Do not start a second processing job against the same output path.

The original Dockerfile and Compose files are not included in this documentation artifact; the environment description records the previously validated setup. Keep the existing files with the project.

## 2. Pipeline and script responsibilities

| Script | Responsibility | Main persistent result |
|---|---|---|
| `scan.py` | Recursively index JPEG files and ExifTool metadata, file size and modification time | `photos` |
| `group.py` | Detect GoPro prefix sequences, order frames by directory/counter, estimate intervals and identify potential rollover merges | `sequences`, `sequence_frames`, `merge_candidates`, `sequences.json` |
| `contact_sheets.py` | Generate sampled contact sheets and merge-boundary previews | WebP files in previews |
| `review.py` | Approve/reject merge candidates; retain decisions keyed by candidate fingerprint | `merge_decisions` |
| `merge.py` | Build logical sequences using approved merges; assign initial GPS-based filenames | `logical_sequences`, `logical_sequence_members`, `logical_sequence_frames` |
| `dates.py` | Resolve UTC dates from GPS, optional clock-segment inference and manual overrides | `recording_dates`, updated filenames |
| `analyze.py` | Analyze downsampled photographs, cache image statistics and quality flags | `frame_analysis` |
| `exposure.py` | Calculate conservative per-frame exposure corrections | `exposure_plan` |
| `render.py` (v7) | Decode, enhance, resize, repeat frames, encode and validate MP4s | Output videos |
| `orient.py` | Experimental OpenCLIP orientation classification | `orientation_predictions` (not applied) |
| `timelapse.py` | Load YAML, translate options into CLI arguments and dispatch scripts | No separate state |

## 3. Processing a new collection

Use a separate metadata database and output directory for each collection. The current project is tuned for GoPro JPEG sequences, not arbitrary videos or cameras. Back up the database before rebuilding derived state. Do not change input files during processing.

```bash
cd /workspace
python3 timelapse.py scan
python3 timelapse.py group --dry-run
python3 timelapse.py group
python3 timelapse.py contact-sheets
```

Review the contact sheets before merging. The original contact-sheet script applies EXIF orientation, whereas production rendering intentionally ignores it. For this collection we used a raw-orientation diagnostic copy:

```bash
sed "s/ImageOps.exif_transpose(im).convert('RGB')/im.convert('RGB')/" \
  /workspace/scripts/contact_sheets.py > /tmp/contact_sheets_raw.py
python3 /tmp/contact_sheets_raw.py --output /previews/contact_sheets_raw
```

The raw contact sheet header may still describe EXIF-adjusted dimensions. This is a known cosmetic limitation. Review the boundary sheets under `merges/`.

```bash
python3 timelapse.py review --list
python3 timelapse.py review --interactive
# Or explicitly approve/reject a candidate:
python3 timelapse.py review --approve G008 G009
# Only after inspecting every candidate, optionally:
# python3 timelapse.py review --approve-all
python3 timelapse.py merge --dry-run
python3 timelapse.py merge
```

Merge approvals are dataset-specific, not hardcoded. Pending candidates block merging by default; `--allow-pending` is an explicit override. `--reject LEFT RIGHT` and `--reset LEFT RIGHT` are also available. Regrouping invalidates derived grouping state; review candidates again if fingerprints change. The merge script creates a database backup if its configured backup file does not already exist; it does not refresh an existing backup.

Resolve dates:

```bash
python3 timelapse.py dates --list-segments
python3 timelapse.py dates --infer --dry-run
python3 timelapse.py dates --infer
python3 timelapse.py dates --list
# Example manual correction (only when date is independently known):
# python3 timelapse.py dates --infer --set G001 2026-11-30
```

The camera clock was incorrect and reset repeatedly. GPS timestamps are preferred. Inference uses segments separated by backward clock jumps, invalid timestamps or gaps exceeding 12 hours. A stable segment requires at least three GPS/camera pairs and offset variation no greater than two seconds. Inferred dates are provisional; dates without evidence remain unknown. Filenames use `YYYY-MM-DD_NNN_SEQUENCE.mp4` or `unknown-date_NNN_SEQUENCE.mp4`. Counters are assigned per date in logical ID order; GPS dates are UTC, not local time. `--clear ID` removes a manual override; include `--infer` when retaining inference behavior. The date stage changes filenames in the database, not existing MP4s or source EXIF.

```bash
python3 timelapse.py analyze --dry-run
python3 timelapse.py analyze
python3 timelapse.py exposure --dry-run
python3 timelapse.py exposure
python3 timelapse.py render --dry-run
python3 timelapse.py render
```

Analysis uses 800x600 images and 12 workers in the YAML. It records luminance, contrast, channel means, percentiles, clipping ratios and Laplacian sharpness. Flags include dark (mean brightness below 35), black (at least 95% of pixels at luminance <=12), bright (at least 50% at luminance >=245), and low sharpness (<40). These are heuristics, not semantic defect detection. `--force` recomputes cached analysis. Exposure and color require current analysis; exposure also requires a current correction plan. Rerun the affected stages after source or analysis changes.

## 4. Image processing and preservation policy

- Preserve all valid photographs assigned to logical time-lapse sequences, including black, finger-obstructed, blurry and tilted frames. Standalone `GOPR` photographs are outside this time-lapse grouping; original video files are not processed.
- Decode JPEGs in raw pixel orientation; no EXIF transpose, automatic rotation, horizon leveling or stabilization. The experimental OpenCLIP classifier was unreliable and was deliberately abandoned for now.
- Exposure correction uses a local median of eligible neighboring frames (21-photo window, strength 0.6, maximum +/-0.5 EV). It breaks neighborhoods at protected frames and large brightness jumps, limits brightening using the 95th percentile and ignores tiny adjustments. Black/dark/bright frames are protected. Finger obstruction is not specifically detected.
- Apply exposure via an approximate sRGB linear-light gain LUT, then fixed saturation and tone curve. Saturation 1.08, contrast 1.05, shadows/highlights 0.0. Color enhancement skips protected dark/black/bright frames. No automatic white balance, HDR reconstruction or sharpening.
- Resize using CPU Lanczos, convert full-range RGB to limited-range video, pad 4:3 content to 16:9 without cropping. A 4000x3000 image becomes 2880x2160 with 480-pixel black bars on each side.
- Stream raw RGB to FFmpeg without full-resolution intermediate image files. Use ordered bounded thread-pool preprocessing. For integer repeat ratios, repeat after scaling inside FFmpeg; fractional ratios fall back to Python repetition. Encode with NVENC.
- No motion interpolation, artificial motion blur, audio or frame removal. The output is deliberately a slideshow/video hybrid. Source JPEG and processing are 8-bit RGB; 10-bit encoding does not restore lost source detail or dynamic range.

## 5. Configuration and usage

`config.yaml` is the authoritative production configuration. The wrapper defaults to `final`; direct `scripts/render.py` defaults to `preview` and has different standalone defaults. Use the wrapper for consistent production output.

| Setting | Final | Preview |
|---|---|---|
| Resolution | 3840x2160 | 1440x1080 |
| Aspect | pad | pad |
| Codec | hevc_nvenc | h264_nvenc |
| Bit depth | 10 | 8 |
| CQ | 12 | 23 |
| Preset | p7 | p4 |
| Playback speed | 3.75x | 3.75x |
| FPS | 30 | 30 |
| Capture interval | 0.5 s | 0.5 s |
| Workers | 6 | 6 |
| Prefetch | 12 (automatic) | 12 (automatic) |
| Exposure / color | enabled | enabled |
| Output | /output/final | /previews/videos |

The wrapper reads paths and per-stage options, rejects unknown keys in the selected stage, prints the effective subprocess command, and forwards explicit CLI options. Wrapper options (`--config`, `--show-command`) must precede the stage name. Stage options follow it. PyYAML is required.

```bash
python3 timelapse.py --help
python3 timelapse.py render --help
python3 timelapse.py --show-command render --sequence G001
python3 timelapse.py render --sequence G001 --sequence G024
python3 timelapse.py render --profile preview --sequence G001
python3 timelapse.py render --sequence G001 --limit 300 --output /output/test
python3 timelapse.py render --sequence G001 --speed 7.5 --cq 16 --workers 4 --output /output/test-fast
python3 timelapse.py render --sequence G001 --no-exposure --no-color --output /output/test-raw
python3 timelapse.py --config /workspace/custom.yaml render --dry-run
```

`--limit N` renders the first N photos per selected sequence and adds `.test-N` to the filename. `--overwrite` explicitly permits replacing existing output. `--prefetch` overrides the default of twice the worker count. `--legacy-repeat` exists for performance comparisons. `--aspect original` requires matching aspect ratios; `crop` fills the target by cropping. CQ is a quality target, not a fixed bitrate. Use HEVC for 10-bit on the RTX 3070.

Frame repetition ratio = FPS × capture interval / playback speed. With 30 FPS, 0.5 s capture and 3.75x speed, the ratio is 4. Each photo is shown for 4/30 seconds; 7.5 distinct photographs per second. The renderer rejects ratios below one to prevent dropping source frames. Capture interval is currently a global render parameter, not automatically selected per recording.

## 6. Current dataset and validation

GoPro HERO7 Black, 4000x3000 JPEGs, nominal 0.5 s capture interval. Input directory occupied approximately 215 GB including non-JPEG files.

| Metric | Result |
|---|---:|
| Indexed JPEGs | 88,090 |
| Standalone GOPR excluded | 29 |
| Initial time-lapse sequences | 47 |
| Approved rollover merges | 8 |
| Logical sequences | 39 |
| Assigned/analyzed photographs | 88,061 |
| Missing frames / timing anomalies / duplicate assignments | 0 / 0 / 0 |
| Analysis errors | 0 |
| Black / dark / bright flags | 2,938 / 4,037 / 26 |
| Low sharpness flags | 3,528 |
| Exposure-adjusted photographs | 56,392 |
| Exposure-protected photographs | 4,063 |
| Mean absolute exposure correction | 0.115 EV |
| Expected final video frames | 352,244 |
| Expected total playback duration | 3h 15m 41.47s |

Approved merges: G008_G009, G013_G014, G016_G017, G022_G023, G029_G030, G032_G033, G037_G038, G039_G040. These were visually reviewed at counter rollover boundaries. GPS was present in only three logical sequences (G001, G035, G047). Date inference dry run yielded 3 GPS dates, 13 inferred and 23 unknown. Whether that inference was committed was not confirmed; inspect `dates --list` and current filenames before production rendering.

## 7. Performance history

| Version | Change | Measured benchmark |
|---|---|---|
| Early renderer | MJPEG pipe | Unexpected duplicate frames; rejected |
| v3 | Raw RGB pipe and frame count verification | 625 photos at 15x, 108.276 s |
| v4 | Exposure planning/application | Visually approved |
| v5 | Fixed color enhancement | Visually approved; 100 photos in 45.908 s at 3.75x |
| v6 | FFmpeg repeats after scaling | 100 photos in 32.728 s; 300 in 97.280 s |
| v7 | Ordered parallel preprocessing | 300 photos in 52.180 s with six workers |
| Unified CLI | YAML dispatcher over v7 | 300 photos in 52.819 s |

Worker benchmark (300 photos, G001):

| Workers | Prefetch | Wall time (s) | Photos/s |
|---:|---:|---:|---:|
| 1 | 2 | 101.094 | 2.97 |
| 2 | 4 | 59.954 | 5.00 |
| 4 | 8 | 54.809 | 5.47 |
| 6 | 12 | 52.180 | 5.75 |
| 8 | 16 | 51.768 | 5.80 |
| 12 | 24 | 52.668 | 5.70 |

Six workers selected because eight were only 0.8% faster with higher CPU and memory requirements. All six worker configurations returned SSIM 1.000000 (infinite dB) against v6 on the 300-photo sample; unified CLI also returned the same result. This validates the tested decoded frames, not every possible dataset or byte-identical MP4 files.

Synthetic CPU scaling: 6.333 s for 300 frames; CUDA round-trip scaling: 9.574 s. CUDA direct HEVC Main10 encoding worked, but GPU scaling with host transfers was slower. CPU Lanczos retained. Concurrent renderers, exposure LUT caching and fully GPU-resident scaling were deferred because current speed is acceptable.

Estimated full rendering time at six workers: ~4h15m, versus ~7h56m v6 and ~11h14m v5. These extrapolate from small G001 benchmarks; actual time and output size vary with content, I/O and sequence overhead. Full production rendering has not yet been confirmed.

## 8. Integrity checks and recovery

The renderer writes `*.partial.mp4`, checks FFmpeg exit status and uses FFprobe to compare the reported frame count against the expected count. It then replaces the destination with the completed file. On handled exceptions it removes the partial output; abrupt termination may leave one behind. It does not currently checksum or fully decode every production video automatically.

Inspect logical sequences and expected frame counts:

```bash
sqlite3 -header -column /metadata/timelapse.db \
  'SELECT logical_id,filename,frame_count,frame_count*4 AS expected_frames FROM logical_sequences ORDER BY logical_id;'
```

Check exposure protection:

```bash
sqlite3 -header -column /metadata/timelapse.db \
  'SELECT COUNT(*) AS black_frames,SUM(e.ev != 0) AS incorrectly_adjusted FROM exposure_plan e JOIN frame_analysis a ON a.path=e.path WHERE a.is_black=1;'
```

Expected 2938 black frames and zero adjusted; global result not yet confirmed. Inspect a video:

```bash
ffprobe -v error -select_streams v:0 \
  -show_entries stream=codec_name,profile,width,height,pix_fmt,avg_frame_rate,nb_frames,duration \
  -of json /output/final/2026-11-30_001_G001.mp4
```

Expected for G001: HEVC Main10, 3840x2160, yuv420p10le, 30 FPS, 2500 frames, ~83.333 s. Use actual current filename from SQLite if different. Optional full decode check:

```bash
ffmpeg -v error -xerror -i /output/final/2026-11-30_001_G001.mp4 -map 0:v:0 -f null -
```

If interrupted, ensure the previous renderer is stopped, inspect completed outputs and partial files, and select unfinished logical IDs explicitly:

```bash
python3 timelapse.py render --sequence G003 --sequence G004
```

Those IDs are examples, not a detected recovery queue. Existing files are not proof of integrity or matching configuration. Do not blindly overwrite or delete outputs. If deliberately replacing a verified stale/corrupt video, select that sequence and use `--overwrite`. Back up metadata with SQLite's backup command while processing is stopped:

```bash
sqlite3 /metadata/timelapse.db ".backup /metadata/timelapse-checkpoint.db"
```

## 9. Remaining work

### Priority: reliability and production

- [ ] Render all 39 logical sequences and verify final outputs, frame counts, duration, resolution, codec and full decode integrity.
- [ ] Confirm committed date resolution and review unknown/inferred dates; verify global exposure protection query.
- [ ] Implement persistent rendering job state, source/configuration fingerprints, output checksum, failure details and timing.
- [ ] Implement sequence-level resume, retry and status commands. Proposed commands: `render --resume`, `render --retry-failed`, `status`, `verify`. **These are not implemented.** Never use them as current commands.
- [ ] Define safe stale-output handling and recovery of interrupted partial files; avoid silently replacing valid outputs.

### Open-source readiness

- [ ] Consolidate the raw-orientation contact-sheet option instead of using a temporary sed-generated script.
- [ ] Add automated tests for grouping, rollover, date inference, cache invalidation, CLI configuration, frame ordering, frame counts and recovery.
- [ ] Improve dependency pinning, reproducible Docker builds, platform checks and support for systems without NVIDIA GPUs.
- [ ] Document database migrations and configuration schema; validate mixed capture intervals and dimensions, additional cameras and file naming schemes.
- [ ] Choose a license, remove dataset-specific artifacts from the distribution, add sample fixtures, `.gitignore`, changelog and contribution instructions. No license has been selected yet.

### Optional / explicitly deferred

- [ ] More reliable orientation detection, stabilization, automatic white balance (currently disabled by design).
- [ ] Concurrent sequence rendering, exposure LUT caching, GPU-resident scaling (no further speed work requested).
- [ ] Optional semantic obstruction detection for reporting only; do not remove black or finger frames without changing the preservation policy explicitly.

## 10. Scope of this checkpoint

This README documents the existing scripts and observed test results. It was checked against the available Python sources and YAML configuration. Docker configuration is based on the earlier validated environment description, not a fresh inspection of the host. No source code or processing settings were changed while preparing this README. No full render, new benchmark or resume implementation was performed as part of this documentation task.
