extends SceneTree
## GTM footage capture. Added for the marketing videos; the game does not use it.
## Boots the real game (scenes/main.tscn) and plays a list of actions from a JSON file
## (spec=<file> after "--"): key presses, waits, camera moves, the Autopilot on a road,
## cue marks (printed with the Movie Maker frame they fall on) and stills.
## Run it through tools/gtm_capture/rec.sh, which also makes the temporary override.cfg.

var opts: Dictionary = {}
var spec: Dictionary = {}
var main: Node
var game: Node
var cam: Camera3D
var rig: Rig
var frame0: int = 0
var movie: bool = false
var dest: String = ""
var ap: Autopilot
var track: Track
var _fog: Dictionary = {}
var _season: Array = []


## Runs last in every iteration: moves the capture camera, re-applies the look overrides, and
## draws the frame itself when the (hidden) window drew nothing (see tools/video/demo.gd).
class Rig extends Node:
	var fn: Callable
	var late: Callable
	var t: float = 0.0
	var dt: float = 0.0
	var forced: int = 0
	var _drawn: int = -1

	func _init() -> void:
		process_mode = Node.PROCESS_MODE_ALWAYS
		process_priority = 1 << 30

	func _process(delta: float) -> void:
		t += delta
		dt = delta
		if fn.is_valid():
			fn.call(t)
		if late.is_valid():
			late.call()
		var drawn := Engine.get_frames_drawn()
		if drawn == _drawn:
			RenderingServer.force_draw(false, delta)
			forced += 1
		_drawn = drawn


func _initialize() -> void:
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--"):
			continue
		var kv := arg.split("=", true, 1)
		if kv.size() == 2:
			opts[kv[0]] = kv[1]
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(str(opts.get("spec", ""))))
	if not (parsed is Dictionary):
		print("GTM bad spec")
		quit(2)
		return
	spec = parsed
	dest = str(spec.get("dest", "/tmp/gtm"))
	DirAccess.make_dir_recursive_absolute(dest)
	movie = OS.has_feature("movie")
	# A capture run never starts the map compiler (no sheet is baked from here).
	MapCompiler._looked = true
	MapCompiler._uv = ""
	game = root.get_node("Game")
	game.set_setting("music_volume", float(spec.get("music", 0.0)))
	root.close_requested.connect(func() -> void: print("GTM window close requested at frame %d" % _f()))
	frame0 = Engine.get_process_frames()
	rig = Rig.new()
	rig.late = _late
	root.add_child(rig)
	cam = Camera3D.new()
	cam.name = "GtmCamera"
	cam.near = 0.2
	cam.far = 16000.0
	cam.physics_interpolation_mode = Node.PHYSICS_INTERPOLATION_MODE_OFF
	root.add_child(cam)
	main = (load("res://scenes/main.tscn") as PackedScene).instantiate()
	root.add_child(main)
	_run.call_deferred()


func _run() -> void:
	var actions: Array = spec.get("actions", [])
	for a: Variant in actions:
		await _do(a as Dictionary)
	print("GTM DONE frames=%d forced=%d" % [_f(), rig.forced])
	game.request_quit(0)


func _f() -> int:
	return Engine.get_process_frames() - frame0


func _do(a: Dictionary) -> void:
	if a.has("log"):
		print("GTM ", a["log"])
	if a.has("state"):
		await _until_state(str(a["state"]), float(a.get("timeout", 180.0)))
	if a.has("view"):
		var want := str(a["view"])
		await _until(func() -> bool: return str(game.menu_view) == want, 30.0, "view " + want)
	if a.has("route"):
		_route(str(a["route"]), bool(a.get("session", true)))
	if a.has("car"):
		await _car(a["car"] as Dictionary)
	if a.has("autopilot"):
		_menu_autopilot(a["autopilot"] as Dictionary)
	if a.has("cam"):
		_cam(a["cam"] as Dictionary)
	if a.has("load"):
		await _load(a["load"])
	if a.has("ui"):
		main.ui.set_ui_visible(bool(a["ui"]))
	if a.has("hud"):
		main.ui.set_hud_visible(bool(a["hud"]))
	if a.has("fog"):
		_fog = a["fog"]
	if a.has("season"):
		_season = a["season"]
	if a.has("place"):
		game.request_place(str(a["place"]))
	if a.has("start"):
		game.request_start(str(a["start"][0]), str(a["start"][1]))
	if a.has("open_japan"):
		main.ui.title._open_japan()
	if a.has("throttle"):
		if float(a["throttle"]) > 0.0:
			Input.action_press(&"throttle", float(a["throttle"]))
		else:
			Input.action_release(&"throttle")
	if a.has("focus_map"):
		for i in 3:
			if _focused_map() == str(a["focus_map"]):
				break
			await _key("Left")
			await _wait(0.55)
		print("GTM focused map '%s'" % _focused_map())
	if a.has("key"):
		await _key(str(a["key"]))
	if a.has("wait"):
		await _wait(float(a["wait"]))
	if a.has("frames"):
		for i in int(a["frames"]):
			await process_frame
	if a.has("until_s"):
		await _until_s(float(a["until_s"]), float(a.get("timeout", 300.0)))
	if a.has("info"):
		_info()
	if a.has("cue"):
		print("GTM CUE %s %s %d" % [a["cue"], a.get("clip", "clip"), _f()])
	if a.has("still"):
		await _still(str(a["still"]))


# ---------------------------------------------------------------- waits and input

## Seconds of footage (Movie Maker frames at 60 fps); without Movie Maker, real seconds as well.
func _wait(seconds: float) -> void:
	var t0 := Time.get_ticks_msec()
	var n := int(round(seconds * 60.0))
	var i := 0
	while i < n or (not movie and (Time.get_ticks_msec() - t0) / 1000.0 < seconds):
		await process_frame
		i += 1


func _until(cond: Callable, timeout: float, what: String) -> void:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if (Time.get_ticks_msec() - t0) / 1000.0 > timeout * 4.0:
			print("GTM TIMEOUT waiting for %s" % what)
			return
		await process_frame


func _until_state(state_name: String, timeout: float) -> void:
	var s: int = game.State[state_name]
	await _until(func() -> bool: return int(game.state) == s, timeout, "state " + state_name)
	print("GTM state %s at frame %d" % [state_name, _f()])


func _until_s(s: float, timeout: float) -> void:
	var car: Car = _the_car()
	var hint := [-1]
	await _until(func() -> bool:
		if not is_instance_valid(car):
			return true
		hint[0] = track.nearest(car.global_position, hint[0])
		return track.abs_s(hint[0], car.global_position) >= s, timeout, "s %.0f" % s)


func _key(key_name: String) -> void:
	var code := OS.find_keycode_from_string(key_name)
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.physical_keycode = code
	ev.pressed = true
	Input.parse_input_event(ev)
	await process_frame
	await process_frame
	var up := InputEventKey.new()
	up.keycode = code
	up.physical_keycode = code
	up.pressed = false
	Input.parse_input_event(up)
	await process_frame


## Map id of the focused Time Attack card ("" when the focus is elsewhere), as tools/video/demo.gd.
func _focused_map() -> String:
	var f := root.gui_get_focus_owner()
	if f != null and "map" in f and f.map is Dictionary:
		return str(f.map.get("id", ""))
	return ""


func _still(file_name: String) -> void:
	await RenderingServer.frame_post_draw
	var img := root.get_texture().get_image()
	var path := dest.path_join(file_name)
	if file_name.ends_with(".png"):
		img.save_png(path)
	else:
		img.save_jpg(path, 0.9)
	print("GTM STILL %s %dx%d" % [path, img.get_width(), img.get_height()])


# ---------------------------------------------------------------- the world

func _the_car() -> Car:
	var c: Variant = main.car
	if c == null or not is_instance_valid(c):
		c = game.player_car
	return c as Car


## A point: [x, height, z] in the pack's own coordinates, or {r: route, s: metres along it,
## lat, up, dx, dz, fwd} relative to a road.
func _pt(v: Variant) -> Vector3:
	var map: MapWorld = main.map
	if v is Array:
		return map.scene_pos(float(v[0]), float(v[2]), float(v[1]))
	var d: Dictionary = v
	var t: Track = track
	if d.has("r"):
		t = map.routes[str(d["r"])]["track"]
	var s := float(d.get("s", 0.0))
	var p := t.position_at_abs(s, float(d.get("lat", 0.0)))
	if d.has("fwd"):
		p += t.forward_at_abs(s) * float(d["fwd"])
	return p + Vector3(float(d.get("dx", 0.0)), float(d.get("up", 0.0)), float(d.get("dz", 0.0)))


func _v3(v: Variant) -> Vector3:
	return Vector3(float(v[0]), float(v[1]), float(v[2]))


func _route(id: String, with_session: bool) -> void:
	var map: MapWorld = main.map
	if id == "nearest":
		id = map.nearest_route(_the_car().global_position)
	if id != "" and map.routes.has(id) and map.route_id != id:
		map.select_route(id)
		if with_session and main.session != null:
			main.session.setup(map, _the_car(), game.MODE_FREE_ROAM)
	track = map.track
	print("GTM route %s (%s) length %.0f" % [map.route_id, map.routes[map.route_id].get("name", ""), track.length])


## {s, lat, kmh, style, scale}: the car at rest at s on the current road, the Autopilot driving
## it (with kmh). {off: true}: the car out of the simulation (a camera-only shot).
func _car(d: Dictionary) -> void:
	var car := _the_car()
	if track == null:
		track = main.map.track
	if bool(d.get("off", false)):
		car.process_mode = Node.PROCESS_MODE_DISABLED
		if bool(d.get("hide", false)):
			car.visible = false
		return
	var map: MapWorld = main.map
	var xf := track.transform_at_abs(float(d.get("s", 0.0)), float(d.get("lat", 0.0)))
	if map.streamer != null:
		map.streamer.load_blocking(xf.origin)
	car.process_mode = Node.PROCESS_MODE_INHERIT
	car.visible = true
	car.place_at_rest(xf)
	car.launch_hold = false
	car.controlled_by_player = false
	if ap != null and is_instance_valid(ap):
		ap.queue_free()
		ap = null
	if d.has("kmh"):
		ap = Autopilot.new()
		ap.curve = track.to_curve()
		ap.closed = false
		ap.max_speed_kmh = float(d["kmh"])
		ap.speed_scale = float(d.get("scale", 1.0))
		ap.style = StringName(str(d.get("style", "tidy")))
		car.add_child(ap)
	main.chase.road = track
	main.chase.snap()
	await physics_frame
	await physics_frame


## The authored stages: the Autopilot takes the player's car on the selected route (demo.gd).
func _menu_autopilot(d: Dictionary) -> void:
	var car: Car = game.player_car
	car.controlled_by_player = false
	track = main.map.track
	ap = Autopilot.new()
	ap.curve = track.to_curve()
	ap.style = StringName(str(d.get("style", "showoff")))
	if d.has("kmh"):
		ap.max_speed_kmh = float(d["kmh"])
	car.add_child(ap)


func _load(v: Variant) -> void:
	var map: MapWorld = main.map
	var p := cam.global_position
	if not (v is String) and not (v is bool):
		p = _pt(v)
	if map.streamer != null:
		map.streamer.load_blocking(p, 1500.0)
	for i in 6:
		await process_frame


func _info() -> void:
	var map: MapWorld = main.map
	var car := _the_car()
	print("GTM INFO state=%s pack=%s route=%s routes=%d origin=(%.0f, %.0f) sun_dir=%s weights=%s car=%s cam=%s movie=%s size=%s" % [
			game.State.keys()[game.state], MapWorld.pack_id, map.route_id, map.routes.size(), map.origin_x, map.origin_z,
			map.sun_dir, map.atmosphere.weights, car.global_position if car != null else Vector3.ZERO,
			root.get_camera_3d().global_position if root.get_camera_3d() != null else Vector3.ZERO, movie, root.size])
	if bool(spec.get("list_routes", false)):
		for id: String in map.routes:
			var t: Track = map.routes[id]["track"]
			var a := map.pack_xz(t.position_at_abs(0.0))
			var b := map.pack_xz(t.position_at_abs(t.length))
			print("GTM ROUTE %s %s len=%.0f from=(%.0f, %.0f, %.0f) to=(%.0f, %.0f, %.0f)" % [id, map.routes[id].get("name", ""), t.length,
					a.x, t.position_at_abs(0.0).y, a.y, b.x, t.position_at_abs(t.length).y, b.y])


## Re-applied after the game's own update each frame: {end, begin, aerial, scatter} of the fog,
## and season weights [spring, summer, autumn] for the light (thumbnails only).
func _late() -> void:
	if main == null or main.get("map") == null:
		return
	var map: MapWorld = main.map
	if map == null or map.atmosphere == null:
		return
	if _season.size() == 3:
		map._apply_season(Vector3(float(_season[0]), float(_season[1]), float(_season[2])))
	if not _fog.is_empty():
		var env: Environment = map.atmosphere.environment
		if _fog.has("end"):
			env.fog_depth_end = float(_fog["end"])
		if _fog.has("begin"):
			env.fog_depth_begin = float(_fog["begin"])
		if _fog.has("aerial"):
			env.fog_aerial_perspective = float(_fog["aerial"])
		if _fog.has("scatter"):
			env.fog_sun_scatter = float(_fog["scatter"])


# ---------------------------------------------------------------- cameras

func _ease(k: float, kind: String) -> float:
	k = clampf(k, 0.0, 1.0)
	if kind == "smooth":
		return k * k * (3.0 - 2.0 * k)
	return k


func _cam(c: Dictionary) -> void:
	var type := str(c.get("type", "move"))
	rig.fn = Callable()
	rig.t = 0.0
	if track == null and main.map != null:
		track = main.map.track
	if type == "chase":
		main.cine.stop()
		main.chase.road = track
		main.chase.set_mode(str(c.get("mode", "chase")))
		main.chase.make_current()
		main.chase.snap()
		return
	if type == "cine":
		var anchor: float = NAN
		if c.has("anchor"):
			anchor = float(c["anchor"])
		main.cine.cut_to(_the_car(), track, str(c["shot"]), float(c.get("side", 1.0)), anchor)
		return
	main.cine.stop()
	cam.fov = float(c.get("fov", 50.0))
	cam.make_current()
	rig.fn = _cam_fn(type, c)
	rig.fn.call(0.0)


func _cam_fn(type: String, c: Dictionary) -> Callable:
	var total := float(c.get("t", 10.0))
	var kind := str(c.get("ease", "linear"))
	var fov0 := float(c.get("fov", 50.0))
	var fov1 := float(c.get("fov_b", fov0))
	if type == "orbit":
		var ctr := _pt(c["c"])
		var r0 := float(c.get("r", 300.0))
		var r1 := float(c.get("r_b", r0))
		var h0 := float(c.get("h", 150.0))
		var h1 := float(c.get("h_b", h0))
		var a0 := float(c.get("a", 0.0))
		var a1 := float(c.get("a_b", a0))
		var look_dy := float(c.get("look_dy", 0.0))
		return func(t: float) -> void:
			var k := _ease(t / total, kind)
			var ang := deg_to_rad(lerpf(a0, a1, k))
			var r := lerpf(r0, r1, k)
			cam.global_position = ctr + Vector3(sin(ang) * r, lerpf(h0, h1, k), cos(ang) * r)
			cam.look_at(ctr + Vector3.UP * look_dy, Vector3.UP)
			cam.fov = lerpf(fov0, fov1, k)
	if type == "follow" or type == "track":
		# follow: a fixed offset (world axes) from the car, low-passed. track: a camera that
		# stands (or dollies from a to b) and turns with the car.
		var off0 := _v3(c.get("off", [0, 30, 40]))
		var off1 := _v3(c.get("off_b", c.get("off", [0, 30, 40])))
		var a := _pt(c["a"]) if c.has("a") else Vector3.ZERO
		var b := _pt(c["b"]) if c.has("b") else a
		var rate := float(c.get("rate", 4.0))
		var look_up := float(c.get("look_up", 0.8))
		var st := {"p": Vector3.INF}
		return func(t: float) -> void:
			var car := _the_car()
			if car == null:
				return
			var cp: Vector3 = car.get_global_transform_interpolated().origin
			var sp: Vector3 = st["p"]
			if sp == Vector3.INF or sp.distance_to(cp) > 30.0:
				sp = cp
			else:
				sp = sp.lerp(cp, 1.0 - exp(-rate * maxf(rig.dt, 0.001)))
			st["p"] = sp
			var k := _ease(t / total, kind)
			if type == "follow":
				cam.global_position = sp + off0.lerp(off1, k)
			else:
				cam.global_position = a.lerp(b, k)
			cam.look_at(sp + Vector3.UP * look_up, Vector3.UP)
			cam.fov = lerpf(fov0, fov1, k)
	var pa := _pt(c["a"])
	var la := _pt(c["la"])
	var pb := _pt(c["b"]) if c.has("b") else pa
	var lb := _pt(c["lb"]) if c.has("lb") else la
	return func(t: float) -> void:
		var k := _ease(t / total, kind)
		cam.global_position = pa.lerp(pb, k)
		cam.look_at(la.lerp(lb, k), Vector3.UP)
		cam.fov = lerpf(fov0, fov1, k)
