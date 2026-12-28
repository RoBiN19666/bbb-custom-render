# BigBlueButton custom recording renderer

Custom MP4 renderer for BigBlueButton recordings. It takes the normal
`bbb-dl` output and, where supported, rewrites it with a participant/chat
layout:

- screen sharing — the shared screen is the main content, with participants
  (including webcams) and chat in a sidebar;
- presentation slides — the slide timeline from `shapes.svg` is shown as the
  main content, with the same participant/chat sidebar;
- no content — a full participant gallery with webcams and chat;
- in the participant gallery, up to four recently speaking participants with
  webcams get large stage tiles (the whole camera frame is shown with a
  blurred background); if there are more than four, the remaining speakers
  are placed first in the compact grid;
- a speaker stays in the enlarged/highlighted state for 10 seconds after the
  last talking event; short pauses are treated as continuous speech, so a
  teacher who pauses for a couple of seconds while writing does not make the
  tile shrink and grow again; the current speaker is first and the previous
  speaker is second inside their webcam/no-webcam priority (when the two have
  different webcam status, the webcam participant comes first); the previous
  speaker keeps that position while the current speaker is talking, even
  after the 10-second hold; other speakers are sorted webcam-first and then
  by stable join order; silent participants are also webcam-first with stable
  join order inside each group;
- up to 16 gallery tiles are shown; beyond that a `+N` counter represents the
  overflow tiles. The screen-share/slide participant sidebar shows up to 8
  tiles, with a `+N` tile when there are more;
- the top bar is compact: a one-line running date/time, elapsed video time and
  participant count, with smaller meeting/section headings;
- the source bbb-dl video is generated with `--skip-webcam`, so its original
  webcam overlay is not baked into slides or screen-share frames; participant
  cameras are added by the custom renderer from raw camera files instead;
- recordings that have no chat events get no chat panel; when chat was used,
  the panel appears at the first message;
- raw event timestamps are mapped onto the published `bbb-dl` timeline, so
  pre-record time and long pauses are removed from the video while talking
  indicators, chats, polls and camera visibility stay aligned; chat edits and
  deletes are applied, and the published `slides_new.xml` chat is preferred so
  cleared messages do not reappear;
- polls are reconstructed from raw start/vote/publish/stop events and shown in
  a translucent floating window over the main content only while voting
  activity is recent; the card hides after 15 seconds without new votes, final
  results are shown for 12 seconds after publication, and zero-vote/stopped
  polls are not shown;
- the Greenlight admin "Server recordings" page shows a queue summary and a
  per-recording status/progress bar; the MP4 download button is marked
  `aria-disabled` and reads "Видео в обработке" until the rebuild is complete;
- stale render states with no running process are marked failed, and status
  files for recordings that no longer exist are removed, so the queue does not
  spin forever;
- Greenlight has an optional dark theme with the system preference as the
  initial default and a switch next to the user menu; the choice is persisted
  in the browser;
- failed renders get a "Перерендерить" action in the admin recordings table;
  it queues the recording again, using the existing bbb-dl source or rebuilding
  the source when it is missing;
- the admin panel has a "Сервер и рендер" tab with live CPU/RAM/disk/queue
  information, five-minute CPU/RAM sparklines, service states and quick
  access to logs; the tab survives a page refresh via `#bbb-server-admin`;
- that tab and its controls are shown only to users with `ManageSiteSettings`
  (or `super_admin`); the server enforces the same permission check;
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
- BigBlueButton 4.0.0 (the 3.0.x line is intended to be compatible; it is not
  verified by this repository's tests)
- Python 3.12/3.13, Pillow, ffmpeg 6.x
- DejaVu Sans fonts
- Node.js and BBB's `bbb-export-annotations` shape renderers
- CairoSVG (`python3-cairosvg`) for rasterizing annotation overlays

`bbb-dl` is an external GPL-2.0 project. The installer installs it into its own
venv if it is not already present.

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
`install.sh`. The base installer still needs internet/VPN access. The official
installer is downloaded from a pinned commit and verified by SHA-256 before it
is executed; override `BBB_INSTALL_COMMIT`, `BBB_INSTALL_URL` and
`BBB_INSTALL_SHA256` together if a different revision is needed.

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
layout (a backup of the layout is kept). The `?v=` cache-busting values are
recomputed from file hashes on every install, and the old nginx `sub_filter`
injection is removed. Use
`GREENLIGHT_CUSTOM_DIR=/path/to/custom` for a different location. The
`/bbb-custom-status/`, `/bbb-custom-api/`, `/bbb-custom-admin-api/` and
root-only `/bbb-custom-internal/` nginx locations are installed and nginx is
reloaded automatically. Admin and retry session checks use the privileged
loopback nginx route and have a TLS-verified public fallback; they never trust
an unauthenticated listener on Greenlight's unprivileged Docker port.
If `/var/bigbluebutton` is a symlink, the installer resolves it for the status
location's nginx root, so `disable_symlinks` stays enabled without hiding the
status JSON files.

The installer backs up replaced files under
`/root/bbb-custom-render-install-<timestamp>/` and records the mapping in
`MANIFEST.tsv`. `/root/bbb-custom-render-install-latest` points at the most
recent backup.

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

Role markers sit at the top-left of participant tiles. Small tiles use
«М» for moderator and «В» for presenter; large tiles show the full role
words. The «Говорит» badge is shown only on large tiles — the green
border still marks the speaker on every size. Role changes and presenter
reassignments are applied at the time they occur in the recording. Chat
blocks are tinted amber for moderator messages and violet for presenter
messages. A recent speaker is held for 10 seconds, and a speaking
participant with a camera is placed in the stage before participants
without a camera. The current speaker and the previous speaker are pinned
at the top of their webcam/no-webcam priority for as long as the current
speaker talks.

The screen-share «Участники» panel uses three-column avatar tiles with
smaller names and circles. Webcams use a two-column grid, so one webcam
is centered at half width, two sit side by side, and up to four are
shown before the rest fold into the overflow tile. Speaking webcams and
avatars are sorted first. Up to twelve tiles (including overflow) are
shown; the rest go to the overflow counter.

The page uses one 20 px gutter and a compact 64 px top bar; the main
content and sidebar extend to the same 20 px bottom margin. Sidebar
panels use the same 20 px inner padding and 20 px gaps. In the
participants panel, spare height is given to webcam tiles first; the
poll is no longer inserted between participants and chat.

The poll card grows to fit the full question and all options; nothing is
collapsed into «ещё N» and the question is not limited to two lines. It
floats at the top-right of the main area with a semi-transparent
background so the screen share stays visible; in gallery mode a right-side
column is reserved for it and participant tiles are fitted into the
remaining area. Chat is independent of the poll: it keeps the full sidebar
height, grows by borrowing height from the participant panel for a very
long newest message, and only truncates with an ellipsis when even that
maximum is not enough.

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
resumes unfinished recordings (completed ones have a state marker) and
acquires the `bbb-dl` lock per recording, releasing it between recordings so
new recordings and retries are not starved for the whole backfill. To run it
manually:

```bash
sudo systemctl start --no-block bbb-custom-backfill.service
```

This is a long-running job. Progress and state markers are kept in
`/var/bigbluebutton/bbb-custom-state`, so a reboot resumes the queue rather
than starting from the first recording again. Its output is in journald:

```bash
journalctl -u bbb-custom-backfill.service -f
```

The backfill systemd service is intentionally low-priority: it is capped at
400% CPU (four cores) and 6 GB RAM, with idle I/O scheduling and `Nice=10`,
so live conferences keep priority.

Recordings whose `video.mp4` is missing/broken are skipped by the backfill
until `bbb-dl` can rebuild them.

The status watcher also checks newly published recordings that have no
status or source video yet. If the activity guard reports no activity, it
writes the skipped status and marker immediately, so the admin UI shows
"Пропущено" even while another render holds the `bbb-dl` lock.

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

Static slides and a static shared screen still count as content for the skip
decisions, so a content-only recording is not discarded. For trimming, only
content changes (slide/screen transitions) are kept; long static pauses are
shortened or removed. A recording with no `events.xml` at all is not marked
idle when it is ten minutes or shorter, but a long event-less recording is
skipped.

For custom rendering of an existing video, every recording with idle pauses is
trimmed, not only long meetings:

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

The watchdog reads the BBB security salt and server URL from BBB's
properties and calls the checksum API through a root-owned loopback nginx
bridge, with a TLS-verified public fallback. It ends a meeting through the BBB
`end` API. The optional global
`defaultMeetingDuration` setting can still be used as an additional hard cap.

### Old originals

After a custom video is validated, its original bbb-dl `video.mp4` is removed
(the temporary backup is deleted). This is intentional to avoid keeping two
large videos per recording. The raw recording/events remain subject to
BigBlueButton's own retention cleanup; once raw data is gone, re-rendering is
no longer possible.

If a render is interrupted, the original backup is restored at the start of
the next run. A `.done` marker is ignored when the video is missing or when a
source rebuild produced a newer video, so stale markers cannot permanently
suppress a rebuild.

## Configuration

`/etc/bbb-custom-render.conf`:

```bash
BBB_BASE_URL="https://bbb.example/playback/presentation/2.3"
# Optional resource/time bounds (seconds):
# FFPROBE_TIMEOUT=30
# BBB_DL_TIMEOUT=43200
# RENDER_TIMEOUT=43200
# ENCODE_TIMEOUT=21600
# GUARD_TIMEOUT=600
# Optional private CA bundle for the public admin-auth fallback:
# BBB_API_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
```

The admin API and retry API authenticate the Greenlight session through the
root-owned `/bbb-custom-internal/session` nginx route. The public HTTPS
fallback verifies TLS. Admin settings are written atomically and limits are
rolled back if applying them fails.

The `bbb-dl` service settings are in
`/etc/systemd/system/bbb-dl.service` (memory/CPU limits). Increase
`MemoryMax` or `CPUQuota` on a larger server if long recordings need more
resources.

## Logs and diagnostics

```bash
journalctl -u bbb-dl.service -f
journalctl -u bbb-idle-watchdog.service -f
journalctl -u bbb-custom-backfill.service -f
journalctl -u bbb-custom-retry.service -f
journalctl -u bbb-custom-admin-api.service -f
systemctl status bbb-dl.path bbb-dl.timer
systemctl status bbb-idle-watchdog.service
systemctl status bbb-custom-backfill.service
tail -f /var/log/bbb-old-recordings-cleanup.log
tail -f /var/log/bbb-cleanup.log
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

Run from the repository:

```bash
sudo ./uninstall.sh
```

This stops/removes the custom systemd units, cron jobs, nginx locations,
logrotate entry, `/opt/bbb-custom`, the custom scripts, and the Greenlight
script/stylesheet tags and compose mount entries. Published videos and the
`/var/bigbluebutton/bbb-custom-*` data directories are left in place.

To return to the files that existed before the install, use the manifest of a
backup:

```bash
sudo ./uninstall.sh --restore /root/bbb-custom-render-install-<timestamp>
```

`--restore` removes the integration and then restores every path listed in
that backup's `MANIFEST.tsv`.

## License

MIT. See [LICENSE](LICENSE).
