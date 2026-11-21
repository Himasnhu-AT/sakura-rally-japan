extends SceneTree
## A place whose map is not built yet, chosen from the title and then given up with Esc: the
## loading card says what the compiler is doing, Esc brings the title back.
##
##   $S --headless --disable-crash-handler --path . -s res://tools/build/place_cancel.gd -- haruna [--shots=<dir>]

var _shots := ""


func _initialize() -> void:
	_run.call_deferred()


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
	var id := "haruna"
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--shots="):
			_shots = a.get_slice("=", 1)
			DirAccess.make_dir_recursive_absolute(_shots)
		elif not a.begins_with("--"):
			id = a
	var game := root.get_node("Game")
	var main: Node = (load("res://scenes/main.tscn") as PackedScene).instantiate()
	root.add_child(main)
	while game.state != game.State.MENU:
		await process_frame
	await _wait(1.0)
	game.request_place(id)
	await _wait(14.0)
	var label := ""
	if main.map != null and main.map.sheets != null:
		label = main.map.sheets._step_now()
	print("CANCEL after 14 s: state %s, pack %s, compiler says '%s'" % [game.State.keys()[game.state], MapWorld.pack_id, label])
	await _shot("1_building")
	var ev := InputEventAction.new()
	ev.action = &"ui_cancel"
	ev.pressed = true
	Input.parse_input_event(ev)
	var t0 := Time.get_ticks_msec()
	while game.state != game.State.MENU and Time.get_ticks_msec() - t0 < 60000:
		await process_frame
	print("CANCEL Esc: state %s after %.1f s, pack %s, routes %s" % [game.State.keys()[game.state], (Time.get_ticks_msec() - t0) / 1000.0,
			MapWorld.pack_id, main.map.routes.keys() if main.map != null else []])
	await _wait(2.5)
	await _shot("2_title_again")
	game.request_quit(0 if game.state == game.State.MENU else 1)
