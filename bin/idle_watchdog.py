#!/usr/bin/env python3
"""End BigBlueButton meetings after a long period without real activity.

Activity sources:
  - live BBB events from Redis (speech, chat, webcam/screen-share events,
    presentation/whiteboard/poll/reaction/raise-hand events, joins/leaves);
  - BBB API ``videoCount`` for currently active webcams.

Presence alone is not activity.  The watchdog fails safe: it does not end a
meeting if the Redis subscription is down, if it has not yet observed the
meeting for the full timeout, or if the API says a webcam is active.
"""

import argparse
import hashlib
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


BBB_PROPERTIES = "/etc/bigbluebutton/bbb-web.properties"
REDIS_CHANNELS = (
    "from-akka-apps-redis-channel",
    "to-akka-apps-redis-channel",
)

# Events that must never keep a meeting alive.  Connection heartbeats and
# periodic analytics are sent even when nobody is doing anything.
IGNORE_TOKENS = (
    "CheckAlive",
    "CheckGraphqlMiddlewareAlive",
    "UserConnectionAlive",
    "SetUserEchoTestRunning",
    "LearningDashboard",
    "MeetingInfoAnalytics",
    "NotifyUserInMeeting",
    "NotifyAllInMeeting",
    "RecordingStatusChanged",
    "UserGraphqlConnection",
    "SetGroupChatLastSeen",
    "SetUserClientSettings",
    "LiveKit",
    "PadCreated",
    "GroupChatCreated",
    "CreateNewPresentationPod",
    "MeetingCreated",
    "MeetingEnding",
    "MeetingEnded",
    "MeetingDestroyed",
    "DisconnectAllClients",
    "BNSharedNotesCreateCmd",
    "UserRegistered",
    "UserRegisteredResp",
)

ACTIVITY_TOKENS = (
    "ChatMessage",
    "Talking",
    "BroadcastCam",
    "Screenshare",
    "DesktopShare",
    "Presentation",
    "Slide",
    "CurrentPage",
    "Whiteboard",
    "Annotation",
    "Poll",
    "Reaction",
    "RaiseHand",
    "LeftFlag",
    "SharedNotes",
    "SpeechOptions",
    "BroadcastLayout",
    "Layout",
    "Away",
    "JoinedMeeting",
    "LeftMeeting",
    "JoinedVoice",
    "LeftVoice",
)

TALKING_EVENTS = {
    "UserTalkingVoiceEvtMsg",
    "UserTalkingInVoiceConfEvtMsg",
    "UserVoiceStateEvtMsg",
}
SCREEN_START_NAMES = {
    "StartWebRTCDesktopShareEvent",
}
SCREEN_STOP_NAMES = {
    "StopWebRTCDesktopShareEvent",
}
CAM_START_TOKENS = (
    "UserBroadcastCamStarted",
    "CamBroadcastStarted",
)
CAM_STOP_TOKENS = (
    "UserBroadcastCamStopped",
    "CamBroadcastStopped",
)
LEAVE_EVENTS = {
    "UserLeftMeetingEvtMsg",
    "UserLeftVoiceConfToClientEvtMsg",
    "UserLeftVoiceConfEvtMsg",
}
JOIN_EVENTS = {
    "UserJoinedMeetingEvtMsg",
    "UserJoinedVoiceConfToClientEvtMsg",
    "UserJoinedVoiceConfEvtMsg",
}


def log(message):
    print(f"[idle-watchdog] {message}", flush=True)


def is_activity_event(name, body):
    if not name:
        return False
    for token in IGNORE_TOKENS:
        if token in name:
            return False
    if name in JOIN_EVENTS or name in LEAVE_EVENTS:
        return True
    if name in TALKING_EVENTS:
        return True
    for token in ACTIVITY_TOKENS:
        if token in name:
            return True
    return False


def read_problems():
    values = {}
    with open(BBB_PROPERTIES, encoding="utf-8") as handle:
        for line in handle:
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    secret = values.get("securitySalt")
    base = values.get("bigbluebutton.web.serverURL")
    if not secret or not base:
        raise RuntimeError("securitySalt/serverURL not found in BBB properties")
    return secret, base.rstrip("/")


class BBBAPI:
    INTERNAL_API_BASE = "http://127.0.0.1/bbb-custom-internal/bbb-api"

    def __init__(self):
        self.secret, self.base = read_problems()
        parsed = urllib.parse.urlsplit(self.base)
        self.site_host = parsed.hostname or parsed.netloc
        self.public_api_base = f"{self.base}/bigbluebutton/api"
        self.ssl_context = ssl.create_default_context(
            cafile=os.environ.get("BBB_API_CA_BUNDLE") or None,
        )

    def call(self, method, params=None):
        params = params or {}
        query = urllib.parse.urlencode(params)
        checksum = hashlib.sha1((method + query + self.secret).encode()).hexdigest()
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=self.ssl_context),
        )
        last_error = None
        for base, host_header in (
            (self.INTERNAL_API_BASE, self.site_host),
            (self.public_api_base, None),
        ):
            url = f"{base}/{method}?{query}&checksum={checksum}"
            headers = {"Accept": "application/xml, text/xml, */*"}
            if host_header:
                headers["Host"] = host_header
            request = urllib.request.Request(url, headers=headers)
            try:
                with opener.open(request, timeout=20) as response:
                    body = response.read().decode("utf-8", "replace")
                if "<response" in body:
                    return body
                last_error = RuntimeError("BBB API returned a non-XML response")
            except (OSError, urllib.error.URLError, ValueError) as error:
                last_error = error
        raise RuntimeError(f"BBB API unavailable: {last_error}")

    def get_meetings(self):
        root = ET.fromstring(self.call("getMeetings"))
        if root.findtext("returncode") != "SUCCESS":
            raise RuntimeError(root.findtext("message") or "getMeetings failed")
        result = []
        for meeting in root.findall(".//meeting"):
            meeting_id = meeting.findtext("meetingID")
            internal = meeting.findtext("internalMeetingID")
            if meeting_id:
                result.append({
                    "meetingID": meeting_id,
                    "internalMeetingID": internal,
                    "isBreakout": (meeting.findtext("isBreakout") or "").lower() == "true",
                })
        return result

    def get_meeting_info(self, meeting_id):
        root = ET.fromstring(self.call("getMeetingInfo", {"meetingID": meeting_id}))
        if root.findtext("returncode") != "SUCCESS":
            return None
        return root

    def end_meeting(self, meeting_id, password):
        root = ET.fromstring(self.call("end", {
            "meetingID": meeting_id,
            "password": password,
        }))
        if root.findtext("returncode") != "SUCCESS":
            raise RuntimeError(root.findtext("message") or "end failed")
        return root.findtext("message") or "ended"


class IdleWatchdog:
    def __init__(self, idle_seconds, confirm_seconds, dry_run=False):
        self.idle_seconds = idle_seconds
        self.confirm_seconds = confirm_seconds
        self.dry_run = dry_run
        self.lock = threading.RLock()
        self.states = {}
        self.subscriber_ready = False

    def _new_state(self, meeting_id, now=None):
        now = time.monotonic() if now is None else now
        state = self.states.get(meeting_id)
        if state is None:
            state = {
                "last_activity": now,
                "pending_since": None,
                "talkers": set(),
                "screenshares": set(),
                "cameras": set(),
                "safe": False,
            }
            self.states[meeting_id] = state
        return state

    def mark_activity(self, meeting_id, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            state = self._new_state(meeting_id, now)
            state["last_activity"] = now
            state["pending_since"] = None

    def subscriber_up(self):
        now = time.monotonic()
        with self.lock:
            self.subscriber_ready = True
            for state in self.states.values():
                state["last_activity"] = now
                state["pending_since"] = None
                state["safe"] = False
        log("Redis event subscription is ready")

    def subscriber_down(self):
        with self.lock:
            self.subscriber_ready = False
        log("Redis event subscription is down; ending is paused")

    @staticmethod
    def _meeting_id(payload):
        envelope = payload.get("envelope") or {}
        routing = envelope.get("routing") or {}
        core = payload.get("core") or {}
        header = core.get("header") or {}
        body = core.get("body") or {}
        props = body.get("props") if isinstance(body, dict) else None
        meeting_prop = props.get("meetingProp") if isinstance(props, dict) else None
        return (
            routing.get("meetingId")
            or header.get("meetingId")
            or (meeting_prop.get("intId") if isinstance(meeting_prop, dict) else None)
        )

    def handle_payload(self, payload):
        try:
            data = json.loads(payload)
        except Exception:
            return
        envelope = data.get("envelope") or {}
        name = envelope.get("name") or ""
        meeting_id = self._meeting_id(data)
        if not meeting_id:
            return
        core = data.get("core") or {}
        body = core.get("body") or {}
        if not isinstance(body, dict):
            body = {}
        routing = envelope.get("routing") or {}
        now = time.monotonic()

        if name == "MeetingCreatedEvtMsg":
            with self.lock:
                state = self._new_state(meeting_id, now)
                state["safe"] = True
                state["last_activity"] = now
                state["pending_since"] = None
            return

        user_id = (
            routing.get("userId")
            or body.get("userId")
            or body.get("intId")
            or "__meeting__"
        )

        if name in TALKING_EVENTS:
            talking = body.get("talking")
            if isinstance(talking, bool):
                with self.lock:
                    state = self._new_state(meeting_id, now)
                    if talking:
                        state["talkers"].add(user_id)
                    else:
                        state["talkers"].discard(user_id)
            self.mark_activity(meeting_id, now)
            return

        if name in SCREEN_START_NAMES or "ScreenshareRtmpBroadcastStarted" in name:
            with self.lock:
                state = self._new_state(meeting_id, now)
                state["screenshares"].add(user_id)
            self.mark_activity(meeting_id, now)
            return

        if name in SCREEN_STOP_NAMES or "ScreenshareRtmpBroadcastStopped" in name:
            with self.lock:
                state = self._new_state(meeting_id, now)
                if user_id != "__meeting__":
                    state["screenshares"].discard(user_id)
                else:
                    state["screenshares"].clear()
            self.mark_activity(meeting_id, now)
            return

        if name in LEAVE_EVENTS:
            with self.lock:
                state = self._new_state(meeting_id, now)
                state["talkers"].discard(user_id)
                state["screenshares"].discard(user_id)
                state["cameras"].discard(user_id)
            self.mark_activity(meeting_id, now)
            return

        if any(token in name for token in CAM_START_TOKENS):
            with self.lock:
                state = self._new_state(meeting_id, now)
                state["cameras"].add(user_id)
            self.mark_activity(meeting_id, now)
            return

        if any(token in name for token in CAM_STOP_TOKENS):
            with self.lock:
                state = self._new_state(meeting_id, now)
                if user_id != "__meeting__":
                    state["cameras"].discard(user_id)
                else:
                    state["cameras"].clear()
            self.mark_activity(meeting_id, now)
            return

        if name in JOIN_EVENTS:
            self.mark_activity(meeting_id, now)
            return

        if is_activity_event(name, body):
            self.mark_activity(meeting_id, now)


class RedisSubscriber(threading.Thread):
    def __init__(self, watchdog):
        super().__init__(name="bbb-idle-redis", daemon=True)
        self.watchdog = watchdog
        self.stop_event = threading.Event()
        self.ready = False

    def stop(self):
        self.stop_event.set()

    def _disconnected(self):
        if self.ready:
            self.ready = False
            self.watchdog.subscriber_down()

    def run(self):
        redis_cli = "/usr/bin/redis-cli"
        while not self.stop_event.is_set():
            command = ["stdbuf", "-oL", redis_cli, "--raw", "SUBSCRIBE"]
            command.extend(REDIS_CHANNELS)
            process = None
            try:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                )
                subscribed = set()
                mode = None
                pending_channel = None
                pending_payload = None
                for raw_line in process.stdout:
                    if self.stop_event.is_set():
                        break
                    line = raw_line.rstrip("\r\n")
                    if mode == "sub_channel":
                        pending_channel = line
                        mode = "sub_count"
                        continue
                    if mode == "sub_count":
                        subscribed.add(pending_channel)
                        if len(subscribed) >= len(REDIS_CHANNELS) and not self.ready:
                            self.ready = True
                            self.watchdog.subscriber_up()
                        mode = None
                        continue
                    if mode == "msg_channel":
                        pending_channel = line
                        mode = "msg_payload"
                        continue
                    if mode == "msg_payload":
                        pending_payload = line
                        self.watchdog.handle_payload(pending_payload)
                        mode = None
                        continue
                    if line == "subscribe":
                        mode = "sub_channel"
                    elif line == "message":
                        mode = "msg_channel"
                mode = None
                pending_channel = None
                pending_payload = None
            except Exception as exc:
                log(f"Redis subscriber error: {exc}")
            finally:
                self._disconnected()
                if process is not None:
                    try:
                        process.terminate()
                        process.wait(timeout=3)
                    except Exception:
                        pass
            if not self.stop_event.is_set():
                log("Redis subscriber reconnecting")
                self.stop_event.wait(5)


def parse_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_bool(value):
    return str(value or "").strip().lower() == "true"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--idle-seconds", type=int,
        default=int(os.environ.get("BBB_IDLE_TIMEOUT_SECONDS", "7200")),
    )
    parser.add_argument(
        "--check-seconds", type=int,
        default=int(os.environ.get("BBB_IDLE_CHECK_SECONDS", "60")),
    )
    parser.add_argument(
        "--confirm-seconds", type=int,
        default=int(os.environ.get("BBB_IDLE_CONFIRM_SECONDS", "60")),
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.idle_seconds < 1:
        parser.error("--idle-seconds must be positive")
    if args.check_seconds < 1:
        parser.error("--check-seconds must be positive")
    if args.confirm_seconds < 0:
        parser.error("--confirm-seconds must not be negative")

    api = BBBAPI()
    watchdog = IdleWatchdog(
        args.idle_seconds, args.confirm_seconds, dry_run=args.dry_run,
    )
    subscriber = RedisSubscriber(watchdog)
    subscriber.start()
    log(
        f"started: timeout={args.idle_seconds}s check={args.check_seconds}s "
        f"confirm={args.confirm_seconds}s dry_run={args.dry_run}"
    )

    while True:
        try:
            meetings = api.get_meetings()
        except Exception as exc:
            log(f"getMeetings failed, no endings this cycle: {exc}")
            time.sleep(args.check_seconds)
            continue

        infos = []
        active_internal = set()
        breakout_present = any(meeting.get("isBreakout") for meeting in meetings)
        for meeting in meetings:
            meeting_id = meeting["meetingID"]
            try:
                info = api.get_meeting_info(meeting_id)
            except Exception as exc:
                log(f"getMeetingInfo failed for {meeting_id}: {exc}")
                continue
            if info is None:
                continue
            internal = info.findtext("internalMeetingID")
            if not internal:
                continue
            active_internal.add(internal)
            if parse_bool(info.findtext("isBreakout")):
                breakout_present = True
            infos.append({
                "meetingID": meeting_id,
                "internalMeetingID": internal,
                "info": info,
            })

        now = time.monotonic()
        candidates = []
        with watchdog.lock:
            for meeting_id in list(watchdog.states):
                if meeting_id not in active_internal:
                    del watchdog.states[meeting_id]

            for entry in infos:
                internal = entry["internalMeetingID"]
                info = entry["info"]
                state = watchdog._new_state(internal, now)
                video_count = parse_int(info.findtext("videoCount"))
                if (
                    video_count > 0
                    or state["talkers"]
                    or state["screenshares"]
                    or state["cameras"]
                ):
                    state["last_activity"] = now
                    state["pending_since"] = None
                entry["video_count"] = video_count

            if breakout_present:
                # Breakout activity uses separate meeting IDs.  Do not risk
                # ending a main room while a breakout is active.
                for state in watchdog.states.values():
                    state["last_activity"] = now
                    state["pending_since"] = None
                candidates = []
            else:
                for entry in infos:
                    internal = entry["internalMeetingID"]
                    state = watchdog._new_state(internal, now)
                    idle_age = now - state["last_activity"]
                    if (
                        subscriber.ready
                        and watchdog.subscriber_ready
                        and state["safe"]
                        and idle_age >= args.idle_seconds
                    ):
                        if state["pending_since"] is None:
                            state["pending_since"] = now
                            log(
                                f"meeting {entry['meetingID']} has no activity "
                                f"for {idle_age:.0f}s; confirmation scheduled"
                            )
                        elif now - state["pending_since"] >= args.confirm_seconds:
                            candidates.append(entry)
                    else:
                        state["pending_since"] = None

        for entry in candidates:
            meeting_id = entry["meetingID"]
            internal = entry["internalMeetingID"]
            try:
                fresh = api.get_meeting_info(meeting_id)
            except Exception as exc:
                log(f"final check failed for {meeting_id}: {exc}")
                continue
            if fresh is None:
                continue
            if parse_bool(fresh.findtext("isBreakout")):
                continue
            if parse_int(fresh.findtext("videoCount")) > 0:
                watchdog.mark_activity(internal)
                continue
            with watchdog.lock:
                state = watchdog.states.get(internal)
                if not state or not watchdog.subscriber_ready:
                    continue
                if not state["safe"]:
                    continue
                if state["talkers"] or state["screenshares"] or state["cameras"]:
                    watchdog.mark_activity(internal)
                    continue
                if time.monotonic() - state["last_activity"] < args.idle_seconds:
                    continue
                password = fresh.findtext("moderatorPW")
            if not password:
                log(f"no moderator password for {meeting_id}; not ending")
                continue
            if args.dry_run:
                log(f"dry-run: would end idle meeting {meeting_id}")
                continue
            try:
                message = api.end_meeting(meeting_id, password)
                log(f"ended idle meeting {meeting_id}: {message}")
                with watchdog.lock:
                    watchdog.states.pop(internal, None)
            except Exception as exc:
                log(f"failed to end {meeting_id}: {exc}")

        time.sleep(args.check_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
