extends SceneTree
## The game itself in a place, headless: Main boots as for a player (`--place=<id>` after
## `--`, and `--shift=<m>` to make the origin follow sooner), then the Autopilot takes the
## player's car for a while. Checks what only the real game has: Main moving the car and the
## chase camera with the origin, the session, the HUD's state.
##
##   $S --headless --disable-crash-handler --path . -s res://tools/build/place_play.gd -- \
##       --place=irohazaka --shift=300 --seconds=120 --kmh=90

const DT := 1.0 / 120.0


func _initialize() -> void:
	var seconds := 120.0
	var kmh := 90.0
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--seconds="):
			seconds = float(a.get_slice("=", 1))
		elif a.begins_with("--kmh="):
			kmh = float(a.get_slice("=", 1))
	_run.call_deferred(seconds, kmh)


func _run(seconds: float, kmh: float) -> void:
	var game := root.get_node("Game")
	var main: Node = (load("res://scenes/main.tscn") as PackedScene).instantiate()
	root.add_child(main)
	var waited := 0.0
	while game.state != game.State.FREE_ROAM and waited < 60.0:
		await physics_frame
		waited += DT
	var map: MapWorld = main.map
	var car: Car = main.car
	print("PLAY state=%s after %.1f s; pack %s, route %s, origin (%.0f, %.0f), shift distance %.0f m, near cells %d" % [
			game.State.keys()[game.state], waited, MapWorld.pack_id, map.route_id, map.origin_x, map.origin_z,
			MapWorld.shift_distance, map.streamer.near_count() if map.streamer != null else -1])
	if game.state != game.State.FREE_ROAM:
		game.request_quit(1)
		return
	var track := map.track
	car.controlled_by_player = false
	var ap := Autopilot.new()
	ap.curve = track.to_curve()
	ap.closed = map.closed
	ap.max_speed_kmh = kmh
	car.add_child(ap)
	var shifted := [false]
	map.origin_shifted.connect(func(delta: Vector3) -> void:
		ap.curve_transform = Transform3D(Basis(), ap.curve_transform.origin - delta)
		ap.rebuild()
		shifted[0] = true)
	var chase: Camera3D = main.chase
	var t := 0.0
	var idx := track.nearest(car.global_position)
	var s0 := track.abs_s(idx, car.global_position)
	var off_s := 0.0
	var gap_last := chase.global_position.distance_to(car.global_position)
	var gap_jump := 0.0       # the largest change of the camera's distance to the car in a tick
	var gap_jump_shift := 0.0 # and in a tick with a shift
	var jolt_shift := 0.0
	var last_v := car.linear_velocity
	var lowest := 0.0
	var forward := true # the way the car drives the current piece of road
	var driven := 0.0   # along the pieces before this one
	var pieces := 1
	var ended := false
	var grace := 0.0    # s after taking the next piece in which the car is still on the last one
	while t < seconds:
		await physics_frame
		t += DT
		var pos := car.global_position
		idx = track.nearest(pos, idx, 10)
		var s_now := track.abs_s(idx, pos)
		if not map.closed and not ended and ((forward and s_now > track.length - 30.0) or (not forward and s_now < 30.0)):
			# Japan on demand: a road comes in pieces (one per sheet, cut at junctions); the next one
			var next := _carry_on(map, track, car, track.position_at_abs(track.length if forward else 0.0))
			if next.is_empty():
				ended = true
				print("PLAY reached the end of the road at t=%.0f" % t)
			else:
				driven += absf(s_now - s0)
				track = next["track"]
				forward = next["forward"]
				ap.curve = _line(track, forward)
				ap.curve_transform = Transform3D.IDENTITY
				ap.rebuild()
				idx = track.nearest(pos)
				s0 = track.abs_s(idx, pos)
				pieces += 1
				grace = 4.0
		grace -= DT
		if grace <= 0.0 and absf(track.lateral(idx, pos)) > track.half_width(idx):
			off_s += DT
		if grace <= 0.0:
			lowest = minf(lowest, pos.y - track.point(idx).y)
		var gap := chase.global_position.distance_to(pos)
		if t > 6.0:
			gap_jump = maxf(gap_jump, absf(gap - gap_last))
		if shifted[0]:
			shifted[0] = false
			gap_jump_shift = maxf(gap_jump_shift, absf(gap - gap_last))
			jolt_shift = maxf(jolt_shift, (car.linear_velocity - last_v).length())
		gap_last = gap
		last_v = car.linear_velocity
	print("PLAY DONE %.0f s: %.0f m along %d pieces of road, off the carriageway %.1f s, lowest %.2f m under the road line; %d origin shifts, origin now (%.0f, %.0f), car at scene (%.0f, %.0f)" % [
			seconds, driven + absf(track.abs_s(idx, car.global_position) - s0), pieces, off_s, lowest, map.shifts, map.origin_x, map.origin_z,
			car.global_position.x, car.global_position.z])
	print("PLAY camera: its distance to the car changes by at most %.3f m in a tick, %.3f m in a tick with a shift; the car's velocity changes by %.3f m/s across a shift" % [
			gap_jump, gap_jump_shift, jolt_shift])
	if map.streamer != null:
		print("PLAY stream %s" % map.streamer.stats)
	if map.sheets != null:
		print("PLAY sheets %s" % map.sheets.stats)
	game.request_quit(0)


## The road that carries on from the end `at` of `from`: {track, forward}, or {} at a dead end.
func _carry_on(map: MapWorld, from: Track, car: Car, at: Vector3) -> Dictionary:
	var nose := -car.global_basis.z
	var best := {}
	var best_left := 60.0
	for id: String in map.routes:
		var t: Track = map.routes[id]["track"]
		if t == from:
			continue
		var i := t.nearest(at)
		if t.point(i).distance_to(at) > 8.0:
			continue
		var fwd := t.forward(i).dot(nose) > 0.0
		var s := t.abs_s(i, at)
		var left := t.length - s if fwd else s
		if left > best_left:
			best_left = left
			best = {"track": t, "forward": fwd}
	return best


func _line(t: Track, forward: bool) -> Curve3D:
	var c := Curve3D.new()
	var n := int(t.length / 6.0)
	for k in n + 1:
		var s := minf(k * 6.0, t.length)
		c.add_point(t.position_at_abs(s if forward else t.length - s) + Vector3.UP * 0.3)
	return c
