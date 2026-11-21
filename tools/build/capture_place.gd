extends SceneTree
## Views of a place pack (tools/mapgen/japan.py) for judging it without playing: chase-height
## shots along its default route, every tunnel portal and a look inside, the first junctions
## from above, and two aerials.
##
##   $S --disable-crash-handler --summer-offscreen --audio-driver Dummy --path . \
##       -s res://tools/build/capture_place.gd -- irohazaka /tmp/place 8
##
## Arguments: place id, output folder, chase shots along the route, the route (default: the pack's).

const PostFXScript := preload("res://scripts/fx/post_fx.gd")

var map: MapWorld
var cam: Camera3D


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	var place := args[0] if args.size() > 0 else "irohazaka"
	var out_dir := args[1] if args.size() > 1 else "/tmp/place"
	var shots := int(args[2]) if args.size() > 2 else 8
	DirAccess.make_dir_recursive_absolute(out_dir)
	root.size = Vector2i(1600, 900)
	DisplayServer.window_set_size(Vector2i(1600, 900))
	_run.call_deferred(place, out_dir, shots, args[3] if args.size() > 3 else "")


func _run(place: String, out_dir: String, shots: int, route: String) -> void:
	if place.begins_with("japan:"):
		# "japan:<name>" or "japan:<lat>,<lon>": anywhere in Japan (sheets baked on demand)
		var where := place.get_slice(":", 1)
		var cfg: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(MapWorld.pack_json("japan")))
		var starts: Dictionary = cfg["japan"]["starts"]
		MapWorld.start_lat = float(starts[where]["at"][0]) if starts.has(where) else float(where.get_slice(",", 0))
		MapWorld.start_lon = float(starts[where]["at"][1]) if starts.has(where) else float(where.get_slice(",", 1))
		place = "japan"
	MapWorld.pack_id = place
	MapWorld.shift_distance = 2000.0 # as in the game: the origin starts at the drive's first cell
	map = MapWorld.new()
	map.map_id = ""
	root.add_child(map)
	await map.build()
	print("BUILD %s stats=%s" % [place, map.stats])
	cam = Camera3D.new()
	cam.fov = 62.0
	cam.near = 0.1
	cam.far = 16000.0
	root.add_child(cam)
	cam.make_current()
	root.add_child(PostFXScript.new())
	for f in 20:
		await process_frame
	if map.routes.has(route):
		map.select_route(route)
	var track := map.track
	for k in shots:
		var s := (float(k) + 0.5) / shots * track.length
		await _chase(track, s, "%s/route_%02d.png" % [out_dir, k])
	# tunnels: the approach to each portal and a look along the bore
	var n := 0
	for rid: String in map.info["roads"]:
		if not map.routes.has(rid):
			continue
		var t: Track = map.routes[rid]["track"]
		for run: Array in map.info["roads"][rid].get("tunnels", []):
			await _chase(t, float(run[0]) - 45.0, "%s/tunnel_%d_in.png" % [out_dir, n])
			await _chase(t, float(run[0]) + 60.0, "%s/tunnel_%d_bore.png" % [out_dir, n])
			await _chase(t, float(run[1]) - 30.0, "%s/tunnel_%d_out.png" % [out_dir, n])
			n += 1
	# junctions: from above the side road, looking at the mouth
	var js: Array = map.info.get("junctions", [])
	for k in mini(4, js.size()):
		var p := map.scene_pos(js[k]["pos"][0], js[k]["pos"][2], js[k]["pos"][1])
		var back := Basis(Vector3.UP, float(js[k]["yaw"])) * Vector3(0, 0, 1)
		cam.global_position = p + back * 22.0 + Vector3.UP * 12.0
		cam.look_at(p - back * 6.0, Vector3.UP)
		if map.streamer != null:
			map.streamer.load_blocking(cam.global_position, 1500.0)
		await _settle(14)
		_save("%s/junction_%d.png" % [out_dir, k])
	if map.sheets != null:
		# Japan: a look round from over the start, and the far ground
		var o := track.transform_at_abs(minf(60.0, track.length * 0.5)).origin
		for k in 4:
			var dir := Vector3(sin(k * PI / 2.0), 0.0, cos(k * PI / 2.0))
			cam.global_position = o + Vector3.UP * 140.0 - dir * 120.0
			cam.look_at(o + dir * 900.0 + Vector3.UP * 40.0, Vector3.UP)
			map.streamer.load_blocking(cam.global_position, 1500.0)
			await _settle(30)
			_save("%s/round_%d.png" % [out_dir, k])
	# aerials over the middle of the route
	var mid := track.transform_at_abs(track.length * 0.5).origin
	cam.global_position = mid + Vector3(260.0, 320.0, 420.0)
	cam.look_at(mid, Vector3.UP)
	if map.streamer != null:
		map.streamer.load_blocking(mid, 1500.0)
	await _settle(40)
	_save("%s/aerial_a.png" % out_dir)
	cam.global_position = mid + Vector3(-900.0, 900.0, -700.0)
	cam.look_at(mid, Vector3.UP)
	await _settle(40)
	_save("%s/aerial_b.png" % out_dir)
	await _shift_test(track, out_dir)
	print("CAPTURE DONE")
	quit()


## The same view before and after the scene's origin moves a cell: the two frames must match
## (the ground's patterns, the season colours and the sway of the trees are laid out in pack
## coordinates, not scene coordinates).
func _shift_test(track: Track, out_dir: String) -> void:
	if map.streamer == null:
		return
	var xf := track.transform_at_abs(track.length * 0.31)
	var fwd := -xf.basis.z
	cam.global_position = xf.origin - fwd * 7.5 + Vector3.UP * 2.6
	cam.look_at(xf.origin + fwd * 14.0 + Vector3.UP * 0.8, Vector3.UP)
	map.streamer.load_blocking(cam.global_position, 1500.0)
	await _settle(20)
	var a := root.get_texture().get_image()
	a.save_png("%s/shift_before.png" % out_dir)
	var delta := Vector3(map.streamer.size, 0.0, -map.streamer.size)
	map.shift_origin(delta)
	cam.global_position -= delta
	cam.reset_physics_interpolation()
	await _settle(3)
	var b := root.get_texture().get_image()
	b.save_png("%s/shift_after.png" % out_dir)
	a.resize(400, 225, Image.INTERPOLATE_BILINEAR)
	b.resize(400, 225, Image.INTERPOLATE_BILINEAR)
	var sum := 0.0
	var worst := 0.0
	for y in 225:
		for x in 400:
			var ca := a.get_pixel(x, y)
			var cb := b.get_pixel(x, y)
			var d := (absf(ca.r - cb.r) + absf(ca.g - cb.g) + absf(ca.b - cb.b)) / 3.0
			sum += d
			worst = maxf(worst, d)
	print("SHIFT TEST origin (%.0f, %.0f): mean difference %.2f of 255, largest %.1f of 255" % [map.origin_x,
			map.origin_z, sum / 90000.0 * 255.0, worst * 255.0])


func _chase(track: Track, s: float, path: String) -> void:
	var xf := track.transform_at_abs(clampf(s, 0.0, track.length - 1.0))
	var fwd := -xf.basis.z
	cam.global_position = xf.origin - fwd * 7.5 + Vector3.UP * 2.6
	cam.look_at(xf.origin + fwd * 14.0 + Vector3.UP * 0.8, Vector3.UP)
	if map.streamer != null:
		map.streamer.load_blocking(cam.global_position, 1500.0) # a still needs its cells now
	await _settle(14)
	_save(path)


func _settle(frames: int) -> void:
	for f in frames:
		await process_frame
	await RenderingServer.frame_post_draw


func _save(path: String) -> void:
	root.get_texture().get_image().save_png(path)
	print("SHOT ", path)
