# BigBlueButton custom recording renderer

Custom MP4 renderer for BigBlueButton recordings. It takes the normal
`bbb-dl` output and, where supported, rewrites it with a participant/chat
layout:

- screen sharing — the shared screen is the main content, with participants
  (including webcams) and chat in a sidebar;
- presentation slides — the slide timeline from `shapes.svg` is shown as the
  main content, with the same participant/chat sidebar;
- no content — a full participant gallery with webcams and chat;
- in the participant gallery, up to four simultaneous active speakers with
  webcams get large stage tiles (the whole camera frame is shown with a
  blurred background); if there are more than four, the remaining speakers
  are placed first in the compact grid;
- up to 16 gallery tiles are shown; beyond that a `+N` counter replaces the
  smallest tiles. The screen-share/slide participant sidebar shows up to 8
  tiles, with a `+N` tile when there are more;
- the top bar is compact: a one-line running date/time, elapsed video time and
  participant count, with smaller meeting/section headings;
- the source bbb-dl video is generated with `--skip-webcam`, so its original
  webcam overlay is not baked into slides or screen-share frames; participant
  cameras are added by the custom renderer from raw camera files instead;
- recordings that have no chat events get no chat panel; when chat was used,
  the panel appears at the first message;
- polls are reconstructed from raw start/vote/publish/stop events and shown in
  the sidebar only while voting activity is recent; the card hides after 15
  seconds without new votes, final results are shown for 12 seconds after
  publication, and zero-vote/stopped polls are not shown;
- the Greenlight admin "Server recordings" page shows a queue summary and a
  per-recording status/progress bar; the MP4 download button is disabled and
  reads "Видео в обработке" until the rebuild is complete;
- Greenlight has an optional dark theme with the system preference as the
  initial default and a switch next to the user menu; the choice is persisted
  in the browser;
- failed renders get a "Перерендерить" action in the admin recordings table;
  it queues the recording again, using the existing bbb-dl source or rebuilding
  the source when it is missing;
- the admin panel has a "Сервер и рендер" tab with live CPU/RAM/disk/queue
  information, service states and quick access to logs;
- render resource limits for `bbb-dl` and background rebuilds can be changed
  from that tab, with an automatic mode and recommended values based on the
  installed CPU/RAM;
- recording and trash retention periods are editable in the same tab;
- a custom favicon can be uploaded from Greenlight's site settings
  (Appearance), next to the branding image;
- long chat sender names are clipped before the timestamp;
- audio is normalized to AAC 48 kHz stereo; trim windows are assembled as one
  source-audio timeline and encoded once, so cuts do not accumulate A/V drift;
- participant webcam tiles in the gallery and the sidebar preserve the source
  camera aspect ratio (blurred background fill instead of cropping/stretching);
- annotations drawn on uploaded presentations and documents are overlaid on
  the slides using BBB's `tldraw.json` timeline: pen and highlighter strokes,
  text, shapes, arrows, lines, sticky notes, and undo/delete events are shown
  at the time they were drawn;
- the original bbb-dl file is validated, replaced and removed only after the
  new render passes validation.

The renderer uses file-level data only (no BBB API calls): `events.xml`,
`camera-*.webm`, `deskshare.webm`, `deskshare.xml`, `shapes.svg`,
`panzooms.xml`, `tldraw.json`, and the bbb-dl `video.mp4` that supplies the
slide frames and audio.

Live render state is published as small JSON files at
`/bbb-custom-status/<recording-id>.json` and
`/bbb-custom-status/queue.json`; the status watcher service updates the active
`bbb-dl` source-download state and the aggregate queue.

## Tested versions

- Ubuntu 24.04
- BigBlueButton 4.0.0 (works with the 3.0.x line as well)
- `bbb-dl` 1.0.13
- Python 3.12, Pillow, ffmpeg 6.x
- DejaVu Sans fonts
- Node.js and BBB's `bbb-export-annotations` shape renderers
- CairoSVG (`python3-cairosvg`) for rasterizing annotation overlays

## Requirements

- An installed BigBlueButton host with the `bigbluebutton` user.
- `/var/bigbluebutton/published/presentation` and
  `/var/bigbluebutton/recording/raw`.
- Root access during installation.
- Network access during installation if `bbb-dl` is not already present.

The installer can install the Python/apt dependencies and `bbb-dl` into
`/opt/bbb-dl-env/venv`. If `bbb-dl` is already installed there, it is left
as-is.

This repository is an overlay for an installed BigBlueButton 4.0.x server,
not a fork of the complete BBB source tree. The base BBB/Greenlight
installation remains the official one (it still needs network/VPN access in
Russia); this repository adds the renderer, Greenlight UI, admin services and
retention tooling on top.

## Install

On a fresh Ubuntu 24.04 host (base BBB 4.0 + this overlay):

```bash
git clone https://github.com/RoBiN19666/bbb-custom-render.git
cd bbb-custom-render
sudo BBB_HOSTNAME=meet.example.com BBB_EMAIL=admin@example.com \
  BBB_VERSION=noble-400 bash bootstrap.sh
```

`bootstrap.sh` calls the official BigBlueButton installer first, then
`install.sh`. The base installer still needs internet/VPN access.

On an already installed BigBlueButton host:

```bash
git clone https://github.com/RoBiN19666/bbb-custom-render.git
cd bbb-custom-render
sudo bash install.sh
```

The installer reads the public URL from
`/etc/bigbluebutton/bbb-web.properties` (`bigbluebutton.web.serverURL`). You
can also provide the complete playback base URL explicitly:

```bash
sudo bash install.sh \
  --base-url https://bbb.example.com/playback/presentation/2.3
```

Useful options:

```text
--base-url URL   full BBB playback base URL
--skip-deps      do not run apt-get/pip
--backfill       start a background backfill of existing recordings
--help           show help
```

If the default Greenlight custom directory `/root/greenlight-v3/custom`
exists, the installer also installs `video-button.js`, `bbb-theme.js` and
`bbb-theme.css`, `bbb-admin-extras.js` there and adds the script/stylesheet tags to the Greenlight
layout (a backup of the layout is kept). Use
`GREENLIGHT_CUSTOM_DIR=/path/to/custom` for a different location. The
`/bbb-custom-status/`, `/bbb-custom-api/` and `/bbb-custom-admin-api/` nginx locations are installed and
nginx is reloaded automatically.

The installer backs up replaced files under
`/root/bbb-custom-render-install-<timestamp>/`.

## How it works

The systemd units run `/usr/local/bin/run-bbb-dl.sh`. It scans published
recordings, uses `bbb-dl` for missing or invalid `video.mp4` files, and then
calls `/usr/local/bin/run-bbb-custom-render.sh`.

Layout selection in `run-bbb-custom-render.sh`:

1. `deskshare/deskshare.webm` + `deskshare.xml` present →
   screen-sharing layout.
2. no desk share, but `shapes.svg` contains `svgs/slide` →
   presentation layout.
3. no content (for example a static/logo-only or webcam-only recording) →
   participant gallery.
4. otherwise the original bbb-dl video is left in place.

Outside a screen-share/slide interval, layouts 1 and 2 fall back to the
participant gallery.

The files are written to:

- `/opt/bbb-custom/` — renderer Python files;
- `/var/bigbluebutton/bbb-custom-work/` — temporary frames/output;
- `/var/bigbluebutton/bbb-custom-state/` — per-recording completion markers;
- `/var/bigbluebutton/bbb-custom-originals/` — temporary original backup,
  removed after a successful render.

## Existing recordings / backfill

New recordings are picked up by `bbb-dl.path` and the hourly
`bbb-dl.timer`. Existing recordings are handled by
`bbb-custom-backfill.service`, which the installer enables for boot. It
resumes unfinished recordings (completed ones have a state marker) and holds
the same lock as `bbb-dl`. To run it manually:

```bash
sudo -u bigbluebutton /usr/local/bin/backfill-bbb-custom-render.sh
```

This is a long-running job. It holds the `bbb-dl` lock so source files do not
change while rendering. Progress and state markers are kept in
`/var/bigbluebutton/bbb-custom-state`, so a reboot resumes the queue rather
than starting from the first recording again. It is written to:

```text
/home/bigbluebutton/bbb-custom-backfill.log
```

The backfill systemd service is intentionally low-priority: it is capped at
400% CPU (four cores) and 6 GB RAM, with idle I/O scheduling and `Nice=10`,
so live conferences keep priority.

Recordings whose `video.mp4` is missing/broken are skipped by the backfill
until `bbb-dl` can rebuild them.

## Idle / runaway recordings

`activity_guard.py` runs before `bbb-dl` and before custom rendering. It
counts only real activity from the raw events and published presentation
data:

- participants talking (`ParticipantTalkingEvent`);
- active webcam or desktop-share tracks;
- presentation slide intervals;
- chat messages.

Participant presence alone does not count: a meeting left open overnight
with one participant still connected must not trigger a multi-hour render.
Active intervals separated by no more than five minutes are merged for
reporting only; the measured active volume itself does not include the gaps.

The default guard skips a recording when:

- there is no activity at all;
- it has less than 30 seconds of activity in a recording longer than 10
  minutes.

For custom rendering of an existing video, every active recording is trimmed,
not only long meetings:

- active windows separated by up to 5 seconds are merged;
- a pause longer than 5 seconds without activity is shortened to 5 seconds:
  2.5 seconds before and 2.5 seconds after the active window;
- the custom renderer renders those windows as separate segments and
  concatenates them into one shortened video;
- this applies to short meetings too.

The guard also runs before `bbb-dl` to avoid generating a huge source for a
runaway meeting. Before `bbb-dl`, a recording is skipped when it has no
meaningful activity, when it is longer than 2 hours with less than 5% active
time, or when it has an idle gap longer than 30 minutes. If the source video
is missing/broken, a trim cannot be made; both `bbb-dl` and the custom
renderer skip the recording.

For skipped recordings,
`run-bbb-dl`/`run-bbb-custom-render` create a
`/var/bigbluebutton/bbb-custom-state/<id>.skipped-idle` marker, so the next
timer run does not retry it.

### Preventing unbounded meetings

BigBlueButton does not have a native "stop recording when the room is quiet"
switch. The recording ends when the meeting ends or when a moderator stops
it.

The installer adds `bbb-idle-watchdog.service`. It subscribes to BBB's Redis
event channels and checks active meetings through the BBB API.

By default a meeting is ended for all participants after **2 hours** without
real activity:

- participants talking;
- active webcam (also cross-checked with API `videoCount`) or screen share;
- chat messages;
- presentation/slide/whiteboard activity, shared-notes edits, polls,
  reactions and raised hands;
- participant joins/leaves.

Connection heartbeats, audio echo-test traffic, learning-dashboard updates and
analytics are explicitly ignored. They are not user activity.

Fail-safe behavior:

- if the Redis subscription is down, ending is paused;
- after the idle timeout, the watchdog waits another confirmation check and
  re-reads the meeting before ending it;
- if a webcam, talking participant or screen share is still active, it does
  not end;
- if any active breakout room exists, ending is paused;
- meetings that were already running when the watchdog started or when its
  Redis subscription reconnected are not ended automatically. This avoids
  acting on incomplete activity history.

The thresholds can be overridden with
`BBB_IDLE_TIMEOUT_SECONDS`, `BBB_IDLE_CHECK_SECONDS` and
`BBB_IDLE_CONFIRM_SECONDS`. For example:

```bash
sudo systemctl edit bbb-idle-watchdog.service
# [Service]
# Environment=BBB_IDLE_TIMEOUT_SECONDS=7200
sudo systemctl daemon-reload
sudo systemctl restart bbb-idle-watchdog.service
```

The watchdog uses the same checksum API access as the renderer and ends a
meeting through the BBB `end` API. The optional global
`defaultMeetingDuration` setting can still be used as an additional hard cap.

### Old originals

After a custom video is validated, its original bbb-dl `video.mp4` is removed
(the temporary backup is deleted). This is intentional to avoid keeping two
large videos per recording. The raw recording/events remain subject to
BigBlueButton's own retention cleanup; once raw data is gone, re-rendering is
no longer possible.

## Configuration

`/etc/bbb-custom-render.conf`:

```bash
BBB_BASE_URL="https://bbb.example/playback/presentation/2.3"
```

The `bbb-dl` service settings are in
`/etc/systemd/system/bbb-dl.service` (memory/CPU limits). Increase
`MemoryMax` or `CPUQuota` on a larger server if long recordings need more
resources.

## Logs and diagnostics

```bash
journalctl -u bbb-dl.service -f
journalctl -u bbb-idle-watchdog.service -f
journalctl -u bbb-custom-backfill.service -f
tail -f /home/bigbluebutton/bbb-custom-backfill.log
systemctl status bbb-dl.path bbb-dl.timer
systemctl status bbb-idle-watchdog.service
systemctl status bbb-custom-backfill.service
```

Useful directories:

```text
/home/bigbluebutton/bbb-dl-broken/        broken/original bbb-dl outputs
/var/bigbluebutton/bbb-custom-state/      completed/ skipped markers
/var/bigbluebutton/bbb-custom-work/       active frame directories
```

## Limitations

- This is an add-on to BBB; it does not install BigBlueButton itself.
- `bbb-dl` is an external GPL-2.0 project and must be installed separately
  or by `install.sh`.
- The presentation layout uses the slide frames already produced by
  `bbb-dl`; it does not re-render SVG slides independently.
- BBB publishes tldraw annotations for slides in `tldraw.json`, but does not
  currently export tldraw shapes for deskshare images (`presentation.rb`
  skips them). Drawings made over a screen share are therefore not overlaid
  by the screen-share layout.
- Custom rendering needs raw BBB events and raw camera/desk-share files.
  BigBlueButton normally cleans raw data after its retention period.
- Poll cards need raw poll events. `polls.json` in the published package only
  contains final published results; it is not enough to show active voting or
  inactivity-driven visibility.
- Long recordings are CPU- and disk-heavy: the renderer builds frames at
  5 fps and encodes a 24 fps MP4. Backfill can take hours or longer.
- The renderer deliberately avoids touching recordings where no supported
  layout is detected.

## Uninstall

Stop/disable the units and restore your previous service/script backup from
`/root/bbb-custom-render-install-*`. Remove `/opt/bbb-custom` and
`/usr/local/bin/run-bbb-custom-render.sh` if no longer needed.

## License

MIT. See [LICENSE](LICENSE).
