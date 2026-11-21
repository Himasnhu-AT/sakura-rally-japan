extends SceneTree
## F, the free camera, in the real game (headless, or offscreen with --shots=<dir>): boots a
## place, presses F, flies up and forward with Shift held, looks at where the car and the camera
## are, presses F again and checks the car drives on.
##
##   $S --headless --disable-crash-handler --path . -s res://tools/build/free_cam_check.gd -- --place=irohazaka

var _shots := ""


func _initialize() -> void:
	_run.call_deferred()


func _key(code: Key, down: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.physical_keycode = code
	ev.pressed = down
	Input.parse_input_event(ev)


func _wait(seconds: float) -> void:
	var t0 := Time.get_ticks_msec()
	while (Time.get_ticks_msec() - t0) / 1000.0 < seconds:
		await process_frame


func _shot(name: String) -> void:
	if _shots == "":
		return
	await RenderingServer.frame_post_draw
	root.get_texture().get_image().save_png(_shots.path_join(name + ".png"))


func _run() -> void:
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--shots="):
			_shots = a.get_slice("=", 1)
			DirAccess.make_dir_recursive_absolute(_shots)
	var game := root.get_node("Game")
	var main: Node = (load("res://scenes/main.tscn") as PackedScene).instantiate()
	root.add_child(main)
	var t0 := Time.get_ticks_msec()
	while game.state != game.State.FREE_ROAM and Time.get_ticks_msec() - t0 < 300000:
		await process_frame
	if game.state != game.State.FREE_ROAM:
		print("FREECAM no free roam (state %s)" % game.State.keys()[game.state])
		game.request_quit(1)
		return
	await _wait(2.0)
	var car: Car = main.car
	var car_at := car.global_position
	await _shot("1_car")
	_key(KEY_F, true)
	await _wait(0.1)
	_key(KEY_F, false)
	await _wait(0.3)
	var cam: Camera3D = root.get_camera_3d()
	var start := cam.global_position
	print("FREECAM on=%s current=%s near cells %d" % [main.free_cam.active, cam.name, main.map.streamer.near_count() if main.map.streamer != null else -1])
	for k: Key in [KEY_SHIFT, KEY_E, KEY_W]:
		_key(k, true)
	await _wait(4.0)
	for k: Key in [KEY_SHIFT, KEY_E, KEY_W]:
		_key(k, false)
	_key(KEY_DOWN, true)
	await _wait(0.5)
	_key(KEY_DOWN, false)
	await _wait(3.0)
	var flown := cam.global_position - start
	print("FREECAM flew %.0f m (%.0f up) in 4 s with Shift; the car moved %.2f m; near cells %d; sheets %s" % [flown.length(), flown.y,
			car.global_position.distance_to(car_at), main.map.streamer.near_count() if main.map.streamer != null else -1,
			main.map.sheets.stats["sheets"] if main.map.sheets != null else "-"])
	await _shot("2_flying")
	_key(KEY_F, true)
	await _wait(0.1)
	_key(KEY_F, false)
	await _wait(2.0)
	print("FREECAM off: active=%s current=%s car moved %.2f m, car processing=%s" % [main.free_cam.active, root.get_camera_3d().name,
			car.global_position.distance_to(car_at), car.process_mode != Node.PROCESS_MODE_DISABLED])
	_key(KEY_W, true)
	await _wait(4.0)
	_key(KEY_W, false)
	print("FREECAM after 4 s of throttle the car is %.1f m on at %.0f km/h" % [car.global_position.distance_to(car_at), car.speed_kmh])
	await _shot("3_back")
	game.request_quit(0)
