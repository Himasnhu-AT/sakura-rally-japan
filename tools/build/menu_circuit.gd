extends SceneTree
## The title's Circuit page end to end, in the real game: the title comes up, the page opens,
## a circuit is drawn on the board with the mouse (a line that crosses itself first, which the
## page must refuse; then a loop in two strokes; --random: the page's made-up circuit instead),
## "Build and drive" has the map compiler make its pack, the Autopilot drives it for a while,
## "menu" brings the page back with the drawing on it.
##
##   $S --headless --disable-crash-handler --path . -s res://tools/build/menu_circuit.gd -- --seconds=60
##   --relief=plain|hills|mountain  --surface=tarmac|gravel|dirt  --seed=<n> (the made-up circuit and its ground)
##   --shots=<dir> with the offscreen renderer: a picture of each step as well

const DT := 1.0 / 120.0

var _shots := ""


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	var seconds := 40.0
	var relief := "hills"
	var surface := "tarmac"
	var seed_ := 7
	var random := false
	for a in OS.get_cmdline_user_args():
		if a == "--random":
			random = true
		if a.begins_with("--shots="):
			_shots = a.get_slice("=", 1)
			DirAccess.make_dir_recursive_absolute(_shots)
		elif a.begins_with("--seconds="):
			seconds = float(a.get_slice("=", 1))
		elif a.begins_with("--relief="):
			relief = a.get_slice("=", 1)
		elif a.begins_with("--surface="):
			surface = a.get_slice("=", 1)
		elif a.begins_with("--seed="):
			seed_ = int(a.get_slice("=", 1))
	var game := root.get_node("Game")
	var main: Node = (load("res://scenes/main.tscn") as PackedScene).instantiate()
	root.add_child(main)
	if not await _state(game, game.State.MENU, 90.0):
		print("MENU never came up")
		game.request_quit(1)
		return
	await _pause(4.0)
	await _shot("1_hub")
	var title: Control = main.ui.title
	title._open_circuit()
	await _pause(1.5)
	await _shot("2_board_empty")
	var page: Control = title._circuit
	page.board.clear()
	if random:
		var rng := RandomNumberGenerator.new()
		rng.seed = seed_
		page.board.random_circuit(rng)
	else:
		# a figure of eight: the page says so and will not build it
		await _stroke(page.board, func(t: float) -> Vector2: return Vector2(sin(t * TAU) * 700.0, sin(t * TAU * 2.0) * 420.0), 0.0, 0.97, 70)
		print("BOARD figure of eight: problem '%s', drive disabled %s" % [page.board.problem(), page.drive_button.disabled])
		await _shot("2b_board_crossed")
		_click(page.board, Vector2(0, 0), MOUSE_BUTTON_RIGHT)
		await _pause(0.2)
		print("BOARD after a right click: %d strokes" % page.board.strokes.size())
		# a loop in two strokes: the second carries on from the end of the first
		var loop := func(t: float) -> Vector2:
			var a := t * TAU
			var r := 620.0 + 190.0 * sin(3.0 * a) + 90.0 * cos(2.0 * a + 1.0)
			return Vector2(cos(a) * r * 1.25, sin(a) * r * 0.85)
		await _stroke(page.board, loop, 0.0, 0.55, 60)
		await _stroke(page.board, loop, 0.6, 0.97, 45)
	page.relief_picker.set_selected(page.RELIEFS.find(relief), true)
	page.surface_picker.set_selected(page.SURFACES.find(surface), true)
	page._seed = seed_
	page._refresh()
	await _pause(1.0)
	await _shot("3_board_drawn")
	print("BOARD %d points, %.0f m, problem '%s', compiler missing '%s'" % [page.board.line().size(), page.board.length(),
			page.board.problem(), game.circuit_compiler_missing()])
	var t0 := Time.get_ticks_msec()
	page.drive_button.pressed.emit()
	await _pause(2.5)
	await _shot("4_building")
	if not await _state(game, game.State.FREE_ROAM, 300.0):
		print("CIRCUIT: no drive after 300 s (state %s)" % game.State.keys()[game.state])
		game.request_quit(1)
		return
	var map: MapWorld = main.map
	var car: Car = main.car
	var track := map.track
	print("CIRCUIT: driving after %.1f s; pack %s, route %s, %.0f m, closed %s, near cells %d" % [
			(Time.get_ticks_msec() - t0) / 1000.0, MapWorld.pack_id, map.route_id, track.length, map.closed,
			map.streamer.near_count() if map.streamer != null else -1])
	await _pause(2.0)
	await _shot("5_start")
	car.controlled_by_player = false
	var ap := Autopilot.new()
	ap.curve = track.to_curve()
	ap.closed = map.closed
	ap.max_speed_kmh = 90.0
	car.add_child(ap)
	map.origin_shifted.connect(func(delta: Vector3) -> void:
		ap.curve_transform = Transform3D(Basis(), ap.curve_transform.origin - delta)
		ap.rebuild())
	var t := 0.0
	var off_s := 0.0
	var lowest := 0.0
	var idx := track.nearest(car.global_position)
	var s0 := track.abs_s(idx, car.global_position)
	var driven := 0.0
	var s_last := s0
	var shot_at := [seconds * 0.3, seconds * 0.6, seconds * 0.9]
	var k := 0
	while t < seconds:
		await physics_frame
		t += DT
		var pos := car.global_position
		idx = track.nearest(pos, idx, 10)
		var s_now := track.abs_s(idx, pos)
		var ds := s_now - s_last
		if ds < -track.length * 0.5:
			ds += track.length
		driven += ds
		s_last = s_now
		if absf(track.lateral(idx, pos)) > track.half_width(idx):
			off_s += DT
		lowest = minf(lowest, pos.y - track.point(idx).y)
		if k < shot_at.size() and t >= float(shot_at[k]):
			await _shot("6_drive_%d" % k)
			k += 1
	print("CIRCUIT DONE %.0f s: %.0f m driven, off the carriageway %.1f s, lowest %.2f m under the road line, %d origin shifts" % [
			seconds, driven, off_s, lowest, map.shifts])
	game.request_menu()
	if not await _state(game, game.State.MENU, 90.0):
		print("MENU did not come back")
		game.request_quit(1)
		return
	await _pause(3.0)
	await _shot("7_back")
	print("MENU back: pack %s, page %s, board %d points" % [MapWorld.pack_id, game.menu_view, title._circuit.board.line().size()])
	game.request_quit(0)


## One stroke on the board with the mouse: pressed at shape(t0), moved to shape(t1) in `steps`
## moves, released. `shape` gives board metres from the board's centre.
func _stroke(board: Control, shape: Callable, t0: float, t1: float, steps: int) -> void:
	var at := func(t: float) -> Vector2:
		var m: Vector2 = shape.call(t)
		return board.global_position + board.size * 0.5 + m * (minf(board.size.x, board.size.y) / float(board.EXTENT))
	_button(at.call(t0), MOUSE_BUTTON_LEFT, true)
	for k in range(1, steps + 1):
		var ev := InputEventMouseMotion.new()
		ev.position = at.call(lerpf(t0, t1, float(k) / steps))
		ev.global_position = ev.position
		ev.button_mask = MOUSE_BUTTON_MASK_LEFT
		root.push_input(ev, true)
		if k % 12 == 0:
			await process_frame
	_button(at.call(t1), MOUSE_BUTTON_LEFT, false)
	await process_frame


func _click(board: Control, metres: Vector2, button: MouseButton) -> void:
	var p := board.global_position + board.size * 0.5 + metres * (minf(board.size.x, board.size.y) / float(board.EXTENT))
	_button(p, button, true)
	_button(p, button, false)


func _button(p: Vector2, button: MouseButton, pressed: bool) -> void:
	var ev := InputEventMouseButton.new()
	ev.position = p
	ev.global_position = p
	ev.button_index = button
	ev.pressed = pressed
	root.push_input(ev, true)


func _state(game: Node, want: int, seconds: float) -> bool:
	var t0 := Time.get_ticks_msec()
	while game.state != want:
		if (Time.get_ticks_msec() - t0) / 1000.0 > seconds:
			return false
		await process_frame
	return true


func _pause(seconds: float) -> void:
	var t0 := Time.get_ticks_msec()
	while (Time.get_ticks_msec() - t0) / 1000.0 < seconds:
		await process_frame


func _shot(name: String) -> void:
	if _shots == "":
		return
	await RenderingServer.frame_post_draw
	root.get_texture().get_image().save_png(_shots.path_join(name + ".png"))
