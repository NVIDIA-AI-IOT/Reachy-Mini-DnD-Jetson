# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Latest-only Wireless camera reader, separate from robot motion and audio owners.

Uses the daemon's existing GStreamer WebRTC signaling service. No ReachyMini
instance, media acquire/release, microphone, audio decoder, or playback device is
created. Optional native dependencies are imported only inside the reader thread.
"""
from __future__ import annotations

import json
import math
from numbers import Real
import queue
import threading
import time


class WirelessTrackingCamera:
    """Reconnect a camera feed without blocking the speech/motion worker."""

    def __init__(self, connection, event=None, width=320, fps=10):
        if connection.mode != 'wireless':
            raise ValueError('Tracking camera requires a Wireless connection.')
        if type(width) is not int or not 160 <= width <= 640:
            raise ValueError('Camera width must be from 160 to 640.')
        if isinstance(fps, bool) or not isinstance(fps, Real) or not math.isfinite(fps) or not 1 <= fps <= 10:
            raise ValueError('Camera frame rate must be from 1 to 10.')
        self.connection, self.event = connection, event
        self.width, self.fps = width - width % 4, math.ceil(fps)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._latest = None
        self._state = 'stopped'
        self._error = None
        self._frames = 0
        self._reconnects = 0

    @property
    def last_error(self):
        with self._lock:
            return self._error

    def _status(self, state, error=None):
        with self._lock:
            changed = self._state != state or self._error != error
            self._state, self._error = state, error
        if changed and self.event:
            try:
                self.event('tracking_camera', state=state, error=error)
            except Exception:
                pass

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._latest = None
            self._thread = threading.Thread(target=self._run, name='tracking-camera', daemon=True)
            self._thread.start()

    def _publish(self, frame, captured_at):
        # The transport owns a fresh copy, never a mapped native buffer. The
        # detector may read it concurrently but cannot mutate the shared image.
        if (not math.isfinite(captured_at) or captured_at > time.monotonic() + .1
                or getattr(frame, 'ndim', 0) != 3 or frame.shape[2] != 3):
            return
        with self._lock:
            if self._stop.is_set() or (self._latest and captured_at <= self._latest[1]):
                return
            frame.setflags(write=False)
            self._latest = (frame, captured_at)
            self._frames += 1
        self._status('streaming')

    def _run(self):
        backoff = 1.
        try:
            while not self._stop.is_set():
                self._status('connecting')
                try:
                    _GstVideoSession(self.connection.host, self.width, self.fps).run(self._stop, self._publish)
                    if not self._stop.is_set():
                        raise RuntimeError('Camera stream ended.')
                except Exception as exc:
                    with self._lock:
                        self._latest = None
                        self._reconnects += 1
                    if not self._stop.is_set():
                        self._status('retrying', str(exc)[:160] or type(exc).__name__)
                if self._stop.wait(backoff):
                    break
                backoff = min(10., backoff * 2)
        finally:
            with self._lock:
                self._latest = None
            self._status('stopped')

    def latest_frame(self):
        with self._lock:
            latest = self._latest
        # Consumers never see a frozen image as a current target after loss.
        if latest is None or not 0 <= time.monotonic() - latest[1] <= .75:
            return None
        return latest

    def snapshot(self):
        with self._lock:
            age = None if self._latest is None else max(0., time.monotonic() - self._latest[1])
            return {'state': self._state, 'error': self._error, 'frames': self._frames,
                    'reconnects': self._reconnects, 'frame_age': age}

    def close(self, timeout=2):
        self._stop.set()
        with self._lock:
            self._latest = None
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0., min(float(timeout), 5.)))


def _receive_only_answer(text):
    # Fail closed if a native-library change negotiates an outgoing media path.
    if any(line.strip() in {'a=sendonly', 'a=sendrecv'} for line in text.splitlines()):
        raise RuntimeError('Camera negotiated an unexpected outgoing media path.')
    if not any(line.startswith('m=video ') for line in text.splitlines()):
        raise RuntimeError('Camera answer has no video stream.')
    return text


def _producer(message):
    peers = message.get('producers', []) if isinstance(message, dict) else []
    matches = [peer['id'] for peer in peers if isinstance(peer, dict)
               and isinstance(peer.get('id'), str)
               and isinstance(peer.get('meta'), dict)
               and peer['meta'].get('name') in {'reachymini', 'reachy_mini'}]
    if len(matches) != 1:
        raise RuntimeError('Expected one Reachy camera producer on the configured robot.')
    return matches[0]


def _video_transform(width, fps):
    # Drop surplus decoded frames, then scale their native YUV planes. BGR
    # conversion only sees the small images consumed by the detector.
    return (f'videorate drop-only=true ! video/x-raw,framerate={fps}/1 ! '
            'videoscale ! '
            f'video/x-raw,width=[1,{width}],height=[1,{width * 3 // 4}],pixel-aspect-ratio=1/1 ! '
            'videoconvert ! video/x-raw,format=BGR')


class _GstVideoSession:
    """One bounded WebRTC subscription; all native objects stay in this session."""

    def __init__(self, host, width, fps):
        self.host, self.width, self.fps = host, width, fps
        self._events = queue.Queue(maxsize=128)
        self._overflow = threading.Event()
        self._sink = None
        self._video_linked = False
        self._closing = False

    def _enqueue(self, kind, value=None):
        if self._closing:
            return
        try:
            self._events.put_nowait((kind, value))
        except queue.Full:
            self._overflow.set()

    def _promise(self, kind):
        def done(promise, *_):
            try:
                reply = promise.get_reply()
                if reply is not None and reply.has_field('error'):
                    raise RuntimeError('Camera SDP negotiation failed.')
                value = None
                if kind == 'answer':
                    # Preserve owners until conversion: PyGObject's boxed SDP
                    # objects can outlive a temporary Gst.Structure otherwise.
                    answer = reply.get_value('answer')
                    sdp = answer.sdp
                    value = sdp.as_text()
                self._enqueue(kind, value)
            except Exception:
                self._enqueue('error', 'Camera SDP negotiation failed.')
        return self.Gst.Promise.new_with_change_func(done, None, None)

    def _description(self, text, kind):
        _, sdp = self.GstSdp.SDPMessage.new()
        if self.GstSdp.sdp_message_parse_buffer(text.encode(), sdp) != self.GstSdp.SDPResult.OK:
            raise RuntimeError('Invalid camera SDP.')
        return self.GstWebRTC.WebRTCSessionDescription.new(kind, sdp)

    def _incoming(self, _, pad):
        Gst = self.Gst
        if self._closing or pad.direction != Gst.PadDirection.SRC:
            return
        try:
            caps = pad.get_current_caps()
            media = caps.get_structure(0).get_string('media') if caps else None
            if media == 'audio':
                # Some daemon/GStreamer pairs insist on offering an audio RTP
                # stream. Discard packets before decoding or exposing samples;
                # there is no audio source, device, or outgoing RTP chain.
                sink = Gst.ElementFactory.make('fakesink')
                sink.set_property('sync', False)
                sink.set_property('async', False)
                self.pipeline.add(sink)
                sink.sync_state_with_parent()
                pad.link(sink.get_static_pad('sink'))
                return
            if media != 'video' or self._video_linked:
                raise RuntimeError('Unexpected camera media stream.')
            self._video_linked = True
            encoding = caps.get_structure(0).get_string('encoding-name')
            codecs = {'H264': 'rtph264depay ! h264parse ! openh264dec',
                      'VP8': 'rtpvp8depay ! vp8dec'}
            if encoding not in codecs:
                raise RuntimeError('Unsupported camera video encoding.')
            # Explicit CPU decoder: auto-selection on Jetson prefers NVMM
            # buffers, which cannot connect to this ordinary BGR appsink.
            chain = Gst.parse_bin_from_description(
                'queue max-size-buffers=2 max-size-bytes=0 max-size-time=0 leaky=downstream ! '
                + codecs[encoding] + ' ! ' + _video_transform(self.width, self.fps) + ' ! '
                'appsink name=video sync=false max-buffers=1 drop=true', True)
            self.pipeline.add(chain)
            chain.sync_state_with_parent()
            if pad.link(chain.get_static_pad('sink')) != Gst.PadLinkReturn.OK:
                raise RuntimeError('Camera frame sink could not link.')
            self._sink = chain.get_by_name('video')
        except Exception:
            self._enqueue('error', 'Camera stream could not be decoded.')

    def _frame(self):
        sink = self._sink
        sample = sink.emit('try-pull-sample', 0) if sink is not None else None
        if sample is None:
            return None
        caps = sample.get_caps()
        structure = caps.get_structure(0)
        width, height = structure.get_value('width'), structure.get_value('height')
        if not (0 < width <= self.width and 0 < height <= self.width * 3 // 4):
            raise RuntimeError('Unexpected camera frame dimensions.')
        buffer = sample.get_buffer()
        clock = self.pipeline.get_clock()
        if clock is None or buffer.pts == self.Gst.CLOCK_TIME_NONE:
            return None
        age = max(0., (clock.get_time() - self.pipeline.get_base_time() - buffer.pts) / self.Gst.SECOND)
        if age > .75:
            return None
        captured_at = time.monotonic() - age
        ok, mapped = buffer.map(self.Gst.MapFlags.READ)
        if not ok:
            return None
        try:
            import numpy as np
            # videoscale keeps aspect ratio; portrait sources may need row padding.
            stride = (width * 3 + 3) // 4 * 4
            if len(mapped.data) != stride * height:
                raise RuntimeError('Unexpected camera frame layout.')
            rows = np.frombuffer(mapped.data, dtype=np.uint8).reshape(height, stride)
            frame = rows[:, :width * 3].reshape(height, width, 3).copy()
            return frame, captured_at
        finally:
            buffer.unmap(mapped)

    def run(self, stop, publish):
        import gi
        gi.require_version('Gst', '1.0')
        gi.require_version('GstWebRTC', '1.0')
        gi.require_version('GstSdp', '1.0')
        from gi.repository import Gst, GstWebRTC, GstSdp
        from websockets.sync.client import connect
        self.Gst, self.GstWebRTC, self.GstSdp = Gst, GstWebRTC, GstSdp
        Gst.init(None)
        for name in ('webrtcbin', 'nicesrc', 'appsink', 'videoconvert', 'videoscale', 'videorate', 'rtph264depay', 'h264parse', 'openh264dec', 'fakesink'):
            if not Gst.ElementFactory.find(name):
                raise RuntimeError(f'Camera GStreamer plugin missing: {name}.')
        self.pipeline = Gst.Pipeline.new('reachy-tracking-camera')
        rtc = Gst.ElementFactory.make('webrtcbin')
        rtc.set_property('bundle-policy', 'max-bundle')
        # Local Wi-Fi does not need the default 200 ms RTP jitter buffer.
        # Retain 80 ms for packet variation; stale-frame checks still apply.
        rtc.set_property('latency', 80)
        self.pipeline.add(rtc)
        rtc.connect('pad-added', self._incoming)
        rtc.connect('on-ice-candidate', lambda _, index, candidate: self._enqueue(
            'ice', {'candidate': candidate, 'sdpMLineIndex': index}))
        # No STUN/TURN configuration: this is the operator's local robot link.
        host = f'[{self.host}]' if ':' in self.host else self.host
        session_id = None
        started = last_frame = time.monotonic()
        received = False
        try:
            self.pipeline.set_state(Gst.State.PLAYING)
            with connect(f'ws://{host}:8443', open_timeout=3, close_timeout=.5,
                         max_size=262144, max_queue=8, ping_interval=10, proxy=None) as ws:
                welcome = json.loads(ws.recv(timeout=3))
                if welcome.get('type') != 'welcome':
                    raise RuntimeError('Unexpected camera signaling service.')
                ws.send(json.dumps({'type': 'list'}))
                listing = json.loads(ws.recv(timeout=3))
                ws.send(json.dumps({'type': 'startSession', 'peerId': _producer(listing)}))
                try:
                    while not stop.is_set():
                        try:
                            msg = json.loads(ws.recv(timeout=.01))
                        except TimeoutError:
                            msg = {}
                        kind = msg.get('type')
                        if kind == 'sessionStarted':
                            session_id = msg['sessionId']
                        elif kind == 'peer' and msg.get('sessionId') == session_id:
                            if 'sdp' in msg:
                                description = msg['sdp']
                                if description.get('type') != 'offer':
                                    raise RuntimeError('Expected camera SDP offer.')
                                offer = self._description(description['sdp'], GstWebRTC.WebRTCSDPType.OFFER)
                                rtc.emit('set-remote-description', offer, self._promise('remote'))
                            elif 'ice' in msg:
                                candidate = msg['ice']
                                rtc.emit('add-ice-candidate', candidate['sdpMLineIndex'], candidate['candidate'])
                        elif kind in {'error', 'endSession'}:
                            raise RuntimeError('Camera signaling session ended.')
                        if self._overflow.is_set():
                            raise RuntimeError('Camera signaling exceeded its queue limit.')
                        while not self._events.empty():
                            action, value = self._events.get_nowait()
                            if action == 'remote':
                                rtc.emit('create-answer', None, self._promise('answer'))
                            elif action == 'answer':
                                value = _receive_only_answer(value)
                                answer = self._description(value, GstWebRTC.WebRTCSDPType.ANSWER)
                                promise = Gst.Promise.new()
                                rtc.emit('set-local-description', answer, promise)
                                promise.interrupt()
                                ws.send(json.dumps({'type': 'peer', 'sessionId': session_id,
                                                    'sdp': {'type': 'answer', 'sdp': value}}))
                            elif action == 'ice':
                                ws.send(json.dumps({'type': 'peer', 'sessionId': session_id, 'ice': value}))
                            elif action == 'error':
                                raise RuntimeError(value)
                        frame = self._frame()
                        if frame is not None:
                            publish(*frame)
                            received, last_frame = True, time.monotonic()
                        if time.monotonic() - (last_frame if received else started) > (3 if received else 12):
                            raise RuntimeError('Camera frame timeout.')
                        if self.pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS):
                            raise RuntimeError('Camera decoder stopped.')
                finally:
                    if session_id:
                        try:
                            ws.send(json.dumps({'type': 'endSession', 'sessionId': session_id}))
                        except Exception:
                            pass
        finally:
            self._closing = True
            self.pipeline.set_state(Gst.State.NULL)
            self._sink = None
