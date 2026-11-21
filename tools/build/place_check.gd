extends SceneTree
## Headless check of a place pack (tools/mapgen/japan.py, docs/JAPAN.md): the world builds, every
## route's spawn stands on its road, and the autopilot drives the default route for a while
## without leaving the world.
##
##   $S --headless --disable-crash-handler --path . -s res://tools/build/place_check.gd -- irohazaka 90
##
## Arguments: the place id, the seconds to drive (default 60; 0 skips the drive; the drive ends
## early at the end of the road), the route to drive (default: the pack's) and the driver's top
## speed in km/h (0: the Autopilot's own, which is far too fast for a real mountain road
## downhill; 80 tells whether the road itself is clear), and the distance in metres at which the
## scene's origin follows the car (MapWorld.shift_distance; 0: it stays put).

const DT := 1.0 / 120.0


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	var place := args[0] if args.size() > 0 else "irohazaka"
	var seconds := float(args[1]) if args.size() > 1 else 60.0
	MapWorld.shift_distance = float(args[4]) if args.size() > 4 else 0.0
	_run.call_deferred(place, seconds, args[2] if args.size() > 2 else "", float(args[3]) if args.size() > 3 else 0.0)


func _run(place: String, seconds: float, route: String, top_kmh: float) -> void:
	await process_frame
	# "japan:<name>" or "japan:<lat>,<lon>": anywhere in Japan, its sheets baked on demand
	if place.begins_with("japan:"):
		var where := place.get_slice(":", 1)
		var cfg: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(MapWorld.pack_json("japan")))
		var starts: Dictionary = cfg["japan"]["starts"]
		if starts.has(where):
			MapWorld.start_lat = float(starts[where]["at"][0])
			MapWorld.start_lon = float(starts[where]["at"][1])
		else:
			MapWorld.start_lat = float(where.get_slice(",", 0))
			MapWorld.start_lon = float(where.get_slice(",", 1))
		place = "japan"
	MapWorld.pack_id = place
	var map := MapWorld.new()
	map.name = "Map"
	map.map_id = ""
	root.add_child(map)
	map.build_progress.connect(func(_f: float, label: String) -> void:
		if label.begins_with("Building") and label.ends_with("0 s"):
			print("  ", label))
	await map.build()
	if not map.is_built:
		print("WORLD not built")
		quit(1)
		return
	print("WORLD %s %d ms stats=%s" % [place, map.stats["build_ms"], map.stats])
	if map.sheets != null:
		print("JAPAN start %.4f, %.4f: origin (%.0f, %.0f), sheets %s, route %s (%s)" % [MapWorld.start_lat,
				MapWorld.start_lon, map.origin_x, map.origin_z, map.sheets.stats, map.route_id,
				map.routes[map.route_id].get("name", "")])
	print("ROUTES %d default=%s" % [map.routes.size(), map.route_id])
	var start_xz := map.pack_xz(map.spawn.origin) # the start, whatever the origin does afterwards
	if map.streamer != null:
		print("CELLS %s of %.0f m, near %d built at the start, %d MB static memory" % [map.streamer.count,
				map.streamer.size, map.streamer.near_count(), OS.get_static_memory_usage() / 1048576])
	for f in 4:
		await physics_frame
	# the drive comes first: on a streamed place it runs with the cells arriving as in the game
	if seconds > 0.0:
		await _drive(map, seconds, route, top_kmh)
	if map.streamer != null:
		var t0 := Time.get_ticks_msec()
		if map.sheets != null:
			# every sheet built so far at once is more shapes than the physics server holds (262,144):
			# the checks below take what lies within 3 km of the start, and skip what is not built
			map.streamer.load_blocking(map.scene_pos(start_xz.x, start_xz.y), 3000.0)
		else:
			map.streamer.load_all_blocking()
		print("CELLS all %d built in %d ms for the checks below, %d MB static memory" % [map.streamer.near_count(),
				Time.get_ticks_msec() - t0, OS.get_static_memory_usage() / 1048576])
		for f in 4:
			await physics_frame
	var bad := 0
	for id: String in map.routes:
		map.select_route(id)
		var p := map.spawn.origin
		if map.streamer != null and not map.streamer.ready_at(p):
			continue # outside what was built for these checks
		var gy := map.ground_height(p.x, p.z, p.y + 3.0)
		var off := p.y - 0.6 - gy
		var w := map.season_at(p)
		if absf(off) > 0.5:
			bad += 1
		print("ROUTE %s %s length=%.0f m spawn=(%.0f %.0f %.0f) road-ground=%.2f season=(%.2f %.2f %.2f)%s" % [id,
				"loop" if map.closed else "open", map.track.length, p.x, p.y, p.z, off, w.x, w.y, w.z,
				"  BAD" if absf(off) > 0.5 else ""])
	print("SPAWNS %d of %d off their road" % [bad, map.routes.size()])
	_scan(map)
	var game := root.get_node_or_null("Game")
	if game != null:
		game.request_quit(0)
	else:
		quit()


## Every route's carriageway, a ray down every metre on five lines across it: anything that is
## not road within a wheel's reach of the surface (ground through the tarmac, a wall, a prop) or a
## step in the road itself is printed with where it is.
func _scan(map: MapWorld) -> void:
	var space := map.get_world_3d().direct_space_state
	var total := 0
	for id: String in map.routes:
		var t: Track = map.routes[id]["track"]
		var found := 0
		var spots := 0
		var last_s := -100.0
		var s := 4.0
		while s < t.length - 4.0:
			var i := t.index_at_abs(s)
			var hw := t.half_width(i)
			for lat: float in [-hw * 0.85, -0.8, 0.0, 0.8, hw * 0.85]:
				var p := t.position_at_abs(s, lat)
				if map.streamer != null and not map.streamer.ready_at(p):
					continue # the edge of what is built: the next sheet has this ground
				if map.sheets != null and (s < 12.0 or s > t.length - 12.0) and not map.sheets.built_around(p, 20.0):
					continue # a piece's end on the edge of a sheet whose neighbour is not there
				var q := PhysicsRayQueryParameters3D.create(p + Vector3.UP * 2.5, p - Vector3.UP * 3.0, 1 | 4)
				var hit := space.intersect_ray(q)
				var what := ""
				if hit.is_empty():
					what = "no ground"
				else:
					var dy: float = hit["position"].y - p.y
					var body: Object = hit["collider"]
					var is_road: bool = body is Node and (str((body as Node).name).begins_with("road_") \
							or str((body as Node).name).begins_with("mouth_"))
					if not is_road and dy > -0.02:
						what = "%s %.2f m over the road" % [(body as Node).name, dy]
					elif is_road and absf(dy) > 0.2:
						what = "road surface %.2f m off its line" % dy
				if what != "":
					found += 1
					if s - last_s > 6.0:
						spots += 1
						if spots <= 30:
							print("SCAN %s s=%.0f m lateral=%.1f: %s" % [id, s, lat, what])
					last_s = s
			s += 1.0
		total += found
		print("SCAN %s %.0f m: %d rays not on clean road in %d places" % [id, t.length, found, spots])
	print("SCAN TOTAL %d" % total)


func _drive(map: MapWorld, seconds: float, route: String, top_kmh: float) -> void:
	map.select_route(route if map.routes.has(route) else str(map.info.get("default_route", map.route_id)))
	print("DRIVE %s" % map.route_id)
	var streamer := map.streamer
	if streamer != null:
		map.recenter(map.spawn.origin)
		streamer.load_blocking(map.spawn.origin)
	var track := map.track
	var car := (load("res://scenes/car/car.tscn") as PackedScene).instantiate() as Car
	car.controlled_by_player = false
	root.add_child(car)
	car.place_at_rest(map.spawn)
	if streamer != null:
		streamer.focus_node = car
	if DisplayServer.get_name() != "headless":
		# with a renderer (--summer-offscreen): a chase view, so the frame times include drawing
		var cam := Camera3D.new()
		cam.far = 16000.0
		car.add_child(cam)
		cam.position = Vector3(0.0, 2.8, 7.5)
		cam.look_at_from_position(cam.position, Vector3(0.0, 0.8, -14.0), Vector3.UP)
		cam.make_current()
	# wall-clock time of every frame of the drive: a cell arriving must not stall one
	var frames := PackedFloat32Array()
	var last_usec := [Time.get_ticks_usec()]
	var on_frame := func() -> void:
		var now := Time.get_ticks_usec()
		frames.append((now - last_usec[0]) / 1000.0)
		last_usec[0] = now
	process_frame.connect(on_frame)
	var not_ready := 0
	var ap := Autopilot.new()
	var forward := [true] # the way the car drives the current piece of road
	# the origin follows the car: the car and its driver's line move with the world
	var clock := [0.0]
	var shifted := [false]
	var replan := [0.0]
	var shift_jolt := [0.0]
	var shift_frames := PackedInt32Array()
	map.origin_focus = car
	map.origin_shifted.connect(func(delta: Vector3) -> void:
		car.shift_origin(delta)
		# this tool's driver plans its speeds again from the moved line: its own cost, kept
		# apart from the shift's (the game's player needs none of it)
		ap.curve_transform = Transform3D(Basis(), ap.curve_transform.origin - delta)
		ap.rebuild()
		var r0 := Time.get_ticks_usec()
		ap._build()
		replan[0] = maxf(replan[0], (Time.get_ticks_usec() - r0) / 1000.0)
		shift_frames.append(frames.size())
		shifted[0] = true
		print("SHIFT %d t=%.1f by (%.0f, %.0f): origin (%.0f, %.0f), car at (%.0f, %.0f) %.0f km/h" % [map.shifts,
				clock[0], delta.x, delta.z, map.origin_x, map.origin_z, car.global_position.x, car.global_position.z,
				car.linear_velocity.length() * 3.6]))
	ap.curve = _line(track, true)
	ap.closed = map.closed
	if top_kmh > 0.0:
		ap.max_speed_kmh = top_kmh
	car.add_child(ap)
	var idx := track.nearest(car.global_position)
	var travelled := 0.0
	var pieces := 1
	var t := 0.0
	var top := 0.0
	var max_off := 0.0
	var off_s := 0.0
	var lowest := 0.0
	var impacts := [0]
	var jolt := 0.0 # the largest change of velocity in one tick (m/s)
	var last_v := Vector3.ZERO
	car.impact.connect(func(st: float, p: Vector3) -> void:
		if st > 0.25:
			impacts[0] += 1
			var k := track.nearest(p)
			print("IMPACT t=%.1f strength=%.2f s=%.0f m lateral=%.1f m (half width %.1f) height=%.1f m over the road" % [
					clock[0], st, track.dist(k), track.lateral(k, p), track.half_width(k), p.y - track.point(k).y]))
	var next_print := 10.0
	var slow := 0.0
	while t < seconds:
		await physics_frame
		t += DT
		clock[0] = t
		var pos := car.global_position
		idx = track.nearest(pos, idx, 10)
		travelled += car.linear_velocity.length() * DT
		var s_now := track.abs_s(idx, pos)
		if (forward[0] and s_now > track.length - 30.0) or (not forward[0] and s_now < 30.0):
			# the end of this piece: on along the road that carries on from here (the next sheet's
			# piece of the same road, or the road this one joins)
			var next := _carry_on(map, track, car, track.position_at_abs(track.length if forward[0] else 0.0))
			if next.is_empty():
				print("DRIVE reached the end of the road at t=%.0f (%s)" % [t, map.routes.find_key(_route_of(map, track))])
				break
			track = next["track"]
			forward[0] = next["forward"]
			idx = track.nearest(pos)
			ap.curve = _line(track, forward[0])
			ap.curve_transform = Transform3D.IDENTITY
			ap.rebuild()
			pieces += 1
		slow = slow + DT if car.linear_velocity.length() < 1.5 else 0.0
		if slow > 6.0:
			print("DRIVE STUCK at t=%.0f after %.0f m pos=%s y-road=%.2f" % [t, travelled, pos,
					pos.y - track.point(idx).y])
			break
		top = maxf(top, car.linear_velocity.length() * 3.6)
		if t > 2.0:
			jolt = maxf(jolt, (car.linear_velocity - last_v).length())
		if shifted[0]:
			shifted[0] = false
			shift_jolt[0] = maxf(shift_jolt[0], (car.linear_velocity - last_v).length())
		last_v = car.linear_velocity
		var off := absf(track.lateral(idx, pos)) - track.half_width(idx)
		if off > 0.0:
			off_s += DT
			max_off = maxf(max_off, off)
		lowest = minf(lowest, pos.y - track.point(idx).y)
		if streamer != null and not streamer.ready_at(pos):
			not_ready += 1
		if t >= next_print:
			next_print += 10.0
			print("DRIVE t=%.0f %.0f m speed=%.0f km/h y-road=%.2f piece %d%s" % [t, travelled,
					car.linear_velocity.length() * 3.6, pos.y - track.point(idx).y, pieces,
					"" if map.sheets == null else "  sheets %d near cells %d holds %d" % [map.sheets.stats["sheets"],
					streamer.near_count(), map.sheets.stats["holds"]]])
	print("DRIVE DONE %.0f s (of %.0f): %.0f m along the road, top %.0f km/h, off the carriageway %.1f s (max %.1f m), " \
			% [t, seconds, travelled, top, off_s, max_off]
			+ "lowest %.2f m under the road line, hard impacts %d" % [lowest, impacts[0]])
	process_frame.disconnect(on_frame)
	if frames.size() > 10:
		frames.remove_at(0)
		var sorted := frames.duplicate()
		sorted.sort()
		var long_frames := 0
		for f in frames:
			if f > 20.0:
				long_frames += 1
		print("FRAMES %d: median %.1f ms, 99%% %.1f ms, longest %.1f ms, %d over 20 ms" % [frames.size(),
				sorted[sorted.size() / 2], sorted[int(sorted.size() * 0.99)], sorted[sorted.size() - 1], long_frames])
		var worst := 0.0
		for k in shift_frames:
			for q in range(maxi(k - 1, 0), mini(k + 3, frames.size())):
				worst = maxf(worst, frames[q])
		print("SHIFTS %d, longest frame at one %.1f ms (of it this tool's driver replanning its line: up to %.1f ms; the shift itself at most %.1f ms: routes, world, interpolation, listeners %s); largest change of the car's velocity in a tick: across a shift %.2f m/s, over the whole drive %.2f m/s" % [
				map.shifts, worst, replan[0], float(map.stats.get("shift_ms", 0.0)), map.stats.get("shift_parts_ms", []), shift_jolt[0], jolt])
	if map.sheets != null:
		print("SHEETS %s; road pieces driven %d" % [map.sheets.stats, pieces])
	if streamer != null:
		print("JOBS longest by kind (ms): %s" % streamer.by_job)
		print("STREAM %s; near cells now %d; ticks with the car on a cell without colliders: %d; %d MB static memory" % [
				streamer.stats, streamer.near_count(), not_ready, OS.get_static_memory_usage() / 1048576])
	car.queue_free()


## The driving line along a track, in either direction.
func _line(t: Track, forward: bool) -> Curve3D:
	var c := Curve3D.new()
	var n := int(t.length / 6.0)
	for k in n + 1:
		var s := minf(k * 6.0, t.length)
		c.add_point(t.position_at_abs(s if forward else t.length - s) + Vector3.UP * 0.3)
	return c


func _route_of(map: MapWorld, t: Track) -> Dictionary:
	for id: String in map.routes:
		if map.routes[id]["track"] == t:
			return map.routes[id]
	return {}


## The road that carries on from `at`, the end of track `from` the car is driving to: another
## route passing within 8 m of it, in the direction that has the most road ahead of the car's nose.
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
