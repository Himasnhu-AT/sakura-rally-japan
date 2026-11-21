class_name PixelStream
extends Node
## Pixel streaming, first version (docs/JAPAN.md): the game renders here and a browser shows it
## and drives it. `--stream` or `--stream=<port>` after `--` on the command line starts it
## (Main); open http://localhost:<port>/ in a browser. `--stream-lan` as well lets other
## machines on the network in.
##
## Two sockets: <port> answers the page (assets/web/stream.html) over HTTP, <port + 1> is a
## WebSocket. Out: the frame as JPEG (binary messages; the viewport is read back on the main
## thread, scaled and encoded on a worker thread, one frame in the works at a time, a frame
## skipped when the socket has not sent the last one) and once a second a line of JSON with
## the rates. In: the browser's key events as JSON, turned into the same InputEventKeys a
## keyboard here would give, so every binding of the game works as it is.
##
## What it is not: no sound, one picture format (JPEG: tens of megabits at 30 frames a second,
## fine on a local network), every viewer drives the same car. A hosted service wants hardware
## H.264 over WebRTC and a game instance per player.

const PAGE := "res://assets/web/stream.html"
const MAX_VIEWERS := 4
const BACKLOG := 400000 # bytes not yet sent to a viewer above which it gets no new frame

var port: int = 8930
## The address listened on: this machine only by default. "*" lets other machines on the network
## watch and drive (there is no password: only on a network you trust).
var bind: String = "127.0.0.1"
## Longest side of the streamed picture, frames a second aimed at, JPEG quality.
var size: int = 1280
var fps: float = 30.0
var quality: float = 0.6
## frames: sent in all; bytes: of them; dropped: frames not taken because one was still being
## encoded or a viewer was behind; keys: key events received.
var stats := {"frames": 0, "bytes": 0, "dropped": 0, "keys": 0, "viewers": 0, "encode_ms": 0.0, "grab_ms": 0.0}

var _http := TCPServer.new()
var _ws_server := TCPServer.new()
var _pending: Array[StreamPeerTCP] = [] # HTTP connections whose request is still arriving
var _viewers: Array[WebSocketPeer] = []
var _task: int = -1
var _encoded: PackedByteArray
var _mutex := Mutex.new()
var _next: float = 0.0
var _clock: float = 0.0
var _said: float = 0.0
var _sent_second: int = 0
var _keys := {}


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	for k in 26:
		_keys["Key" + char(65 + k)] = KEY_A + k
	for k in 10:
		_keys["Digit%d" % k] = KEY_0 + k
	_keys.merge({"ArrowUp": KEY_UP, "ArrowDown": KEY_DOWN, "ArrowLeft": KEY_LEFT, "ArrowRight": KEY_RIGHT,
			"Space": KEY_SPACE, "Escape": KEY_ESCAPE, "Enter": KEY_ENTER, "ShiftLeft": KEY_SHIFT, "ShiftRight": KEY_SHIFT,
			"ControlLeft": KEY_CTRL, "Tab": KEY_TAB, "Backspace": KEY_BACKSPACE, "F1": KEY_F1})
	# the pair of ports asked for, or the next pair that is free
	var first := port
	var ok := false
	for attempt in 8:
		port = first + attempt * 2
		_http.stop()
		_ws_server.stop()
		if _http.listen(port, bind) == OK and _ws_server.listen(port + 1, bind) == OK:
			ok = true
			break
	if not ok:
		_http.stop()
		_ws_server.stop()
		push_error("PixelStream: no free pair of ports from %d to %d" % [first, first + 15])
		set_process(false)
		return
	print("PixelStream: open http://localhost:%d/ in a browser (picture and keys on port %d, listening on %s)" % [port, port + 1, bind])


func _exit_tree() -> void:
	if _task >= 0:
		WorkerThreadPool.wait_for_task_completion(_task)
	_http.stop()
	_ws_server.stop()


func _process(delta: float) -> void:
	_clock += delta if Engine.time_scale > 0.0 else 1.0 / 60.0
	_serve_page()
	_accept()
	_receive()
	_send()
	if _clock - _said >= 1.0:
		_said = _clock
		var line := JSON.stringify({"fps": Engine.get_frames_per_second(), "sent": _sent_second,
				"kb": int(stats["bytes"] / maxf(stats["frames"], 1.0) / 1024.0), "viewers": _viewers.size()})
		_sent_second = 0
		for v in _viewers:
			if v.get_ready_state() == WebSocketPeer.STATE_OPEN:
				v.send_text(line)


## The page, to whoever asks on the HTTP port.
func _serve_page() -> void:
	while _http.is_connection_available():
		_pending.append(_http.take_connection())
	for c in _pending.duplicate():
		c.poll()
		if c.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			_pending.erase(c)
			continue
		if c.get_available_bytes() == 0:
			continue
		c.get_utf8_string(c.get_available_bytes()) # the request; whatever it asks, the page is the answer
		var body := FileAccess.get_file_as_string(PAGE).replace("__WS_PORT__", str(port + 1)).to_utf8_buffer()
		c.put_data(("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %d\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n" % body.size()).to_utf8_buffer())
		c.put_data(body)
		c.disconnect_from_host()
		_pending.erase(c)


func _accept() -> void:
	while _ws_server.is_connection_available():
		var conn := _ws_server.take_connection()
		if _viewers.size() >= MAX_VIEWERS:
			conn.disconnect_from_host()
			continue
		var ws := WebSocketPeer.new()
		ws.outbound_buffer_size = 4 * 1024 * 1024
		if ws.accept_stream(conn) == OK:
			_viewers.append(ws)
	stats["viewers"] = _viewers.size()


## Key events from the viewers, as the keyboard's own.
func _receive() -> void:
	for ws in _viewers.duplicate():
		ws.poll()
		var state: int = ws.get_ready_state()
		if state == WebSocketPeer.STATE_CLOSED:
			_viewers.erase(ws)
			continue
		while state == WebSocketPeer.STATE_OPEN and ws.get_available_packet_count() > 0:
			var packet: PackedByteArray = ws.get_packet()
			if not ws.was_string_packet():
				continue
			var msg: Variant = JSON.parse_string(packet.get_string_from_utf8())
			if typeof(msg) != TYPE_DICTIONARY or not _keys.has(str(msg.get("c", ""))):
				continue
			var ev := InputEventKey.new()
			ev.keycode = _keys[str(msg["c"])]
			ev.physical_keycode = ev.keycode
			ev.pressed = bool(msg.get("d", false))
			Input.parse_input_event(ev)
			stats["keys"] += 1


## The picture: a frame taken when it is time and the encoder is free, sent when it is encoded.
func _send() -> void:
	if _task >= 0 and WorkerThreadPool.is_task_completed(_task):
		WorkerThreadPool.wait_for_task_completion(_task)
		_task = -1
		_mutex.lock()
		var jpg := _encoded
		_mutex.unlock()
		for ws in _viewers:
			if ws.get_ready_state() != WebSocketPeer.STATE_OPEN:
				continue
			if ws.get_current_outbound_buffered_amount() > BACKLOG:
				stats["dropped"] += 1
				continue
			ws.send(jpg)
			stats["frames"] += 1
			stats["bytes"] += jpg.size()
			_sent_second += 1
	if _viewers.is_empty() or _clock < _next:
		return
	if _task >= 0:
		stats["dropped"] += 1
		_next = _clock + 0.5 / fps
		return
	_next = _clock + 1.0 / fps
	var t0 := Time.get_ticks_usec()
	var img := get_viewport().get_texture().get_image()
	stats["grab_ms"] = maxf(stats["grab_ms"], (Time.get_ticks_usec() - t0) / 1000.0)
	if img == null or img.is_empty():
		return
	_task = WorkerThreadPool.add_task(_encode.bind(img), true, "stream frame")


## Runs on a worker thread.
func _encode(img: Image) -> void:
	var t0 := Time.get_ticks_usec()
	var longest := maxi(img.get_width(), img.get_height())
	if longest > size:
		var k := float(size) / longest
		img.resize(int(img.get_width() * k), int(img.get_height() * k), Image.INTERPOLATE_BILINEAR)
	if img.get_format() != Image.FORMAT_RGB8:
		img.convert(Image.FORMAT_RGB8)
	var jpg := img.save_jpg_to_buffer(quality)
	_mutex.lock()
	_encoded = jpg
	stats["encode_ms"] = maxf(stats["encode_ms"], (Time.get_ticks_usec() - t0) / 1000.0)
	_mutex.unlock()
