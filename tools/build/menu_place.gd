extends SceneTree
## The title's Japan page end to end, in the real game: the title comes up, the page lists the
## places, a place is chosen and driven, "menu" brings the title back, and again with another.
##
##   $S --headless --disable-crash-handler --path . -s res://tools/build/menu_place.gd -- irohazaka hakone
##   (with the offscreen renderer and --shots=<dir>: a picture of each step as well)

var _shots := ""


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	var ids: Array[String] = []
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--shots="):
			_shots = a.get_slice("=", 1)
			DirAccess.make_dir_recursive_absolute(_shots)
		elif not a.begins_with("--"):
			ids.append(a)
	var game := root.get_node("Game")
	var main: Node = (load("res://scenes/main.tscn") as PackedScene).instantiate()
	root.add_child(main)
	if not await _state(game, game.State.MENU, 90.0):
		print("MENU never came up")
		game.request_quit(1)
		return
	var places: Array = game.japan_places()
	print("MENU up; places: %s" % ", ".join(places.map(func(p: Dictionary) -> String:
		return "%s%s%s" % [p["id"], "" if p["ready"] else " (not built)", " (experimental)" if p["rough"] else ""])))
	await _pause(4.0)
	await _shot("1_hub")
	main.ui.title._open_japan()
	await _pause(2.0)
	await _shot("2_japan_page")
	var k := 3
	for id in ids:
		var t0 := Time.get_ticks_msec()
		game.request_place(id)
		if not await _state(game, game.State.FREE_ROAM, 600.0):
			print("PLACE %s: no drive after 600 s (state %s)" % [id, game.State.keys()[game.state]])
			game.request_quit(1)
			return
		var map: MapWorld = main.map
		print("PLACE %s: driving after %.1f s; pack %s, route %s (%s), %d routes, near cells %d, start %.4f, %.4f" % [id,
				(Time.get_ticks_msec() - t0) / 1000.0, MapWorld.pack_id, map.route_id, map.routes[map.route_id].get("name", ""),
				map.routes.size(), map.streamer.near_count() if map.streamer != null else -1, MapWorld.start_lat, MapWorld.start_lon])
		await _pause(2.5)
		await _shot("%d_drive_%s" % [k, id])
		t0 = Time.get_ticks_msec()
		game.request_menu()
		if not await _state(game, game.State.MENU, 90.0):
			print("MENU did not come back from %s" % id)
			game.request_quit(1)
			return
		map = main.map
		print("MENU back after %.1f s: pack %s, routes %s, page %s, sheets %s" % [(Time.get_ticks_msec() - t0) / 1000.0,
				MapWorld.pack_id, map.routes.keys(), game.menu_view, map.sheets != null])
		await _pause(3.0)
		await _shot("%d_back_from_%s" % [k + 1, id])
		k += 2
	game.request_quit(0)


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
