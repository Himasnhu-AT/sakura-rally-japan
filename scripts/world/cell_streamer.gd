class_name CellStreamer
extends Node3D
## Streams a place written as cells (tools/mapgen/lib/cells.py, docs/JAPAN.md) around a focus:
## the camera, or `focus_node`.
##
## Two rings. Far: every cell within FAR_RADIUS shows its far file (terrain every 16 m, roads as
## plain ribbons): cheap, read and built on the main thread, one a frame. Near: every cell within
## NEAR_RADIUS of the focus, or within AHEAD_RADIUS of where the focus will be in AHEAD_TIME
## seconds at its present velocity, is built in full and its far version hidden. Cells leave
## again past the *_KEEP distances.
##
## A near cell is read, unpacked and turned into mesh arrays, collider faces and MultiMesh
## buffers on a WorkerThreadPool thread (at most MAX_TASKS at once, nearest to the way ahead
## first). The main thread then puts it into the scene as a list of small jobs (one mesh with
## its collider, one group of props, a batch of collider shapes), spending at most BUDGET_MS a
## frame on them, roads and the ground nearest the focus first; cells that leave are freed a few
## nodes a frame. `load_blocking` does all of it at once for a place the car is about to be
## put (under the loading cover), `load_all_blocking` for tools that look at the whole place.
##
## Cells are stored relative to their own corner; a cell's root stands at
## `map.scene_pos(corner)`, so the scene's numbers stay small wherever the place's origin is
## (MapWorld.shift_origin moves the roots; `on_origin_shift`).

signal cell_ready(key: Vector2i)

const NEAR_RADIUS := 1400.0
const NEAR_KEEP := 1900.0
const FAR_RADIUS := 7000.0
const FAR_KEEP := 8000.0
const AHEAD_TIME := 5.0
const AHEAD_RADIUS := 500.0
const BUDGET_MS := 3.0
const MAX_TASKS := 2
const FREE_STEP := 16
const SHAPES_STEP := 64
const CHUNK := 160.0
const RESCAN_MOVE := 40.0
const NEAR_MAGIC := 0x4e435253 # "SRCN"
const FAR_MAGIC := 0x46435253 # "SRCF"
const TerrainBodyScript := preload("res://scripts/world/terrain_body.gd")

enum { NONE, LOADING, ATTACHING, READY }

class Cell:
	var key: Vector2i
	var has_near: bool
	var has_far: bool
	var root: Node3D
	var far: Node3D
	var near: Node3D
	var state: int = NONE
	var task: int = -1
	var jobs: Array[Callable] = []
	var smash: Array = [] ## [prop name, rows] of the props SoftCourse breaks
	var smash_nodes: Array[MultiMeshInstance3D] = []
	var surface: Dictionary = {} ## the cell's surface grid (TerrainBody.setup arguments)
	var grounds: Array[StaticBody3D] = [] ## its terrain colliders, one a chunk
	var wanted: bool = false
	var prio: float = 0.0

var map: MapWorld
## The node the rings follow instead of the current camera (tools without one).
var focus_node: Node3D
var size: float = 1000.0
var count := Vector2i.ZERO
var dir: String = ""
## Pack coordinates of cell (0, 0)'s corner.
var corner_x: float = 0.0
var corner_z: float = 0.0
var cells: Dictionary = {} ## Vector2i -> Cell (cells that have been wanted)
var index: Dictionary = {} ## "i_j" -> what the cell has (map.json cells.list)
## loads, unloads: near cells built / freed; peak_near: most near cells at once; max_frame_ms:
## the longest a frame spent on jobs; max_job_ms: the longest single job; thread_ms: time the
## worker threads spent, summed; far: far cells built.
var stats := {"loads": 0, "unloads": 0, "peak_near": 0, "max_frame_ms": 0.0, "max_job_ms": 0.0, "thread_ms": 0.0,
		"far": 0, "jobs": 0}

## Longest run of each kind of job (ms), for tuning.
var by_job: Dictionary = {}

var _props: Dictionary = {} ## prop name -> Mesh
var _mutex := Mutex.new()
var _done: Dictionary = {} ## Vector2i -> prepared data, from the worker threads
var _active: int = 0
var _trash: Array[Node] = []
var _scan_at := Vector3.INF
var _last_focus := Vector3.INF
var _velocity := Vector3.ZERO
var _order: Array[Cell] = []
var _open: bool = false


func setup(world: MapWorld) -> void:
	map = world
	var c: Dictionary = map.info["cells"]
	size = float(c["size"])
	count = Vector2i(int(c["count"][0]), int(c["count"][1]))
	dir = str(c["dir"])
	corner_x = float(c["origin"][0])
	corner_z = float(c["origin"][1])
	index = (c["list"] as Dictionary).duplicate()
	_open = count == Vector2i.ZERO # the national grid: cells come and go with their sheets (SheetManager)
	for name_: String in map.info.get("props", []):
		var mesh := map._prop_mesh(name_)
		if mesh != null:
			_props[name_] = mesh


func _exit_tree() -> void:
	for c: Cell in cells.values():
		if c.state == LOADING:
			WorkerThreadPool.wait_for_task_completion(c.task)


# ------------------------------------------------------------------ the rings

func _focus() -> Vector3:
	if is_instance_valid(focus_node):
		return focus_node.global_position
	var cam := get_viewport().get_camera_3d()
	return cam.global_position if cam != null else Vector3.INF


func _process(delta: float) -> void:
	var p := _focus()
	if p != Vector3.INF:
		if _last_focus != Vector3.INF and delta > 0.0 and p.distance_to(_last_focus) < 120.0:
			_velocity = _velocity.lerp((p - _last_focus) / delta, 1.0 - exp(-delta * 4.0))
		_last_focus = p
		if _scan_at == Vector3.INF or p.distance_to(_scan_at) > RESCAN_MOVE:
			_scan_at = p
			_scan(p, p + Vector3(_velocity.x, 0.0, _velocity.z) * AHEAD_TIME)
	_pump(BUDGET_MS)


## Which cells are wanted now, near and far, and in what order.
func _scan(p: Vector3, ahead: Vector3) -> void:
	var local := map.pack_xz(p)
	var ci := int(floor((local.x - corner_x) / size))
	var cj := int(floor((local.y - corner_z) / size))
	var reach := int(ceil(FAR_KEEP / size)) + 1
	for c: Cell in cells.values():
		c.wanted = false
		if not index.has("%d_%d" % [c.key.x, c.key.y]):
			# its sheet left: the cell goes whatever its distance
			if c.state == READY or c.state == ATTACHING:
				_unload(c)
			if c.state == NONE:
				_drop(c)
	_order.clear()
	var i_lo := ci - reach if _open else maxi(0, ci - reach)
	var i_hi := ci + reach + 1 if _open else mini(count.x, ci + reach + 1)
	var j_lo := cj - reach if _open else maxi(0, cj - reach)
	var j_hi := cj + reach + 1 if _open else mini(count.y, cj + reach + 1)
	for j in range(j_lo, j_hi):
		for i in range(i_lo, i_hi):
			var key := Vector2i(i, j)
			if not index.has("%d_%d" % [i, j]):
				continue
			var d := _distance(key, p)
			var da := _distance(key, ahead)
			var c: Cell = cells.get(key)
			if c == null:
				if d > FAR_RADIUS:
					continue
				c = _make(key)
			c.prio = minf(d, da + 200.0)
			c.wanted = c.has_near and (d <= NEAR_RADIUS or da <= AHEAD_RADIUS \
					or (c.state != NONE and d <= NEAR_KEEP))
			if c.has_far and c.far == null and d <= FAR_RADIUS:
				_order.append(c)
			elif c.wanted and c.state == NONE:
				_order.append(c)
			if d > FAR_KEEP and c.state == NONE and not c.wanted:
				_drop(c)
	_order.sort_custom(func(a: Cell, b: Cell) -> bool: return a.prio < b.prio)
	for c: Cell in cells.values():
		if not c.wanted and c.state == READY:
			_unload(c)


## Horizontal distance from a scene point to a cell's square.
func _distance(key: Vector2i, p: Vector3) -> float:
	var o := map.scene_pos(corner_x + key.x * size, corner_z + key.y * size)
	var dx := maxf(maxf(o.x - p.x, p.x - (o.x + size)), 0.0)
	var dz := maxf(maxf(o.z - p.z, p.z - (o.z + size)), 0.0)
	return sqrt(dx * dx + dz * dz)


func _make(key: Vector2i) -> Cell:
	var e: Dictionary = index["%d_%d" % [key.x, key.y]]
	var c := Cell.new()
	c.key = key
	c.has_near = e.has("near")
	c.has_far = e.has("far")
	c.root = Node3D.new()
	c.root.name = "Cell_%d_%d" % [key.x, key.y]
	c.root.position = map.scene_pos(corner_x + key.x * size, corner_z + key.y * size)
	add_child(c.root)
	cells[key] = c
	return c


func _drop(c: Cell) -> void:
	cells.erase(c.key)
	_trash.append(c.root)


# ------------------------------------------------------------------ work, a frame at a time

## Starts loads, takes finished ones, runs jobs and frees what left, for at most `budget_ms`.
func _pump(budget_ms: float) -> void:
	var t0 := Time.get_ticks_usec()
	_collect()
	# far cells: one a frame; near cells: start their threads
	var far_done := false
	for c in _order:
		if c.far == null and c.has_far and not far_done:
			_build_far(c)
			far_done = true
		elif c.wanted and c.state == NONE and _active < MAX_TASKS:
			_start(c)
	_order = _order.filter(func(c: Cell) -> bool:
		return (c.has_far and c.far == null) or (c.wanted and c.state == NONE))
	# jobs, the cell nearest the way ahead first
	var best: Cell = null
	for c: Cell in cells.values():
		if c.state == ATTACHING and (best == null or c.prio < best.prio):
			best = c
	var spent := 0.0
	while best != null and not best.jobs.is_empty():
		var j0 := Time.get_ticks_usec()
		var job: Callable = best.jobs.pop_front()
		job.call()
		var job_ms := (Time.get_ticks_usec() - j0) / 1000.0
		stats["jobs"] += 1
		stats["max_job_ms"] = maxf(stats["max_job_ms"], job_ms)
		var kind := str(job.get_method())
		by_job[kind] = maxf(by_job.get(kind, 0.0), job_ms)
		spent = (Time.get_ticks_usec() - t0) / 1000.0
		if spent >= budget_ms:
			break
	# what left: a few nodes a frame
	if not _trash.is_empty() and spent < budget_ms:
		var n: Node = _trash[0]
		var k := n.get_child_count()
		if k == 0:
			_trash.pop_front()
			n.queue_free()
		else:
			for q in mini(FREE_STEP, k):
				var ch := n.get_child(k - 1 - q)
				if ch.get_child_count() > FREE_STEP:
					_trash.push_front(ch) # a big branch goes piece by piece first
					break
				ch.free()
	stats["max_frame_ms"] = maxf(stats["max_frame_ms"], (Time.get_ticks_usec() - t0) / 1000.0)


func _start(c: Cell) -> void:
	c.state = LOADING
	_active += 1
	c.task = WorkerThreadPool.add_task(_thread_load.bind(c.key), false, "cell %d_%d" % [c.key.x, c.key.y])


## Finished worker loads become job lists.
func _collect() -> void:
	if _active == 0:
		return
	for c: Cell in cells.values():
		if c.state == LOADING and WorkerThreadPool.is_task_completed(c.task):
			_take(c)


## Ends cell `c`'s worker task (waiting for it if it still runs) and plans its jobs.
func _take(c: Cell) -> void:
	WorkerThreadPool.wait_for_task_completion(c.task)
	c.task = -1
	_active -= 1
	_mutex.lock()
	var data: Dictionary = _done.get(c.key, {})
	_done.erase(c.key)
	_mutex.unlock()
	_plan(c, data)


func _unload(c: Cell) -> void:
	_drop_smashables(c)
	if c.near != null:
		_trash.append(c.near)
		c.near.visible = false
	c.near = null
	c.grounds.clear()
	c.surface = {}
	c.jobs.clear()
	c.state = NONE
	if c.far != null:
		c.far.visible = true
	stats["unloads"] += 1


# ------------------------------------------------------------------ files

## A cell file's descriptor and blob: {"info": Dictionary, "bin": PackedByteArray}, or {}.
static func read_cell(path: String, magic: int) -> Dictionary:
	var bytes := FileAccess.get_file_as_bytes(path)
	if bytes.size() < 16 or bytes.decode_u32(0) != magic:
		return {}
	var json_len := bytes.decode_u32(4)
	var raw_len := bytes.decode_u32(8)
	var info: Variant = JSON.parse_string(bytes.slice(16, 16 + json_len).get_string_from_utf8())
	if typeof(info) != TYPE_DICTIONARY:
		return {}
	var bin := bytes.slice(16 + json_len).decompress(raw_len, FileAccess.COMPRESSION_DEFLATE)
	return {"info": info, "bin": bin}


## Mesh arrays of pack descriptor `d` from `bin` (MapWorld._mesh_arrays for any blob).
static func mesh_arrays(d: Dictionary, bin: PackedByteArray, raws: Array) -> Array:
	var arr := []
	arr.resize(Mesh.ARRAY_MAX)
	var off: int = d["offset"]
	var vc: int = d["vcount"]
	for a in d["attrs"]:
		match a:
			"pos":
				arr[Mesh.ARRAY_VERTEX] = bin.slice(off, off + vc * 12).to_vector3_array()
				off += vc * 12
			"nrm":
				arr[Mesh.ARRAY_NORMAL] = bin.slice(off, off + vc * 12).to_vector3_array()
				off += vc * 12
			"col":
				arr[Mesh.ARRAY_COLOR] = bin.slice(off, off + vc * 16).to_color_array()
				off += vc * 16
			"uv":
				arr[Mesh.ARRAY_TEX_UV] = bin.slice(off, off + vc * 8).to_vector2_array()
				off += vc * 8
			"idx":
				var ic: int = d["icount"]
				arr[Mesh.ARRAY_INDEX] = bin.slice(off, off + ic * 4).to_int32_array()
				off += ic * 4
	if d.has("uv2_raw"):
		for r in raws:
			if r["name"] == d["uv2_raw"]:
				arr[Mesh.ARRAY_TEX_UV2] = bin.slice(r["offset"], r["offset"] + r["bytes"]).to_vector2_array()
	return arr


func _path(key: Vector2i, kind: String) -> String:
	var e: Dictionary = index.get("%d_%d" % [key.x, key.y], {})
	return "%s/%d_%d.%s" % [e.get("dir", dir), key.x, key.y, kind]


## A sheet arrived (SheetManager): its cells, by "i_j" in the national grid, with their folder.
func add_cells(list: Dictionary, cells_dir: String) -> void:
	for name_: String in list:
		var e: Dictionary = (list[name_] as Dictionary).duplicate()
		e["dir"] = cells_dir
		index[name_] = e
	_scan_at = Vector3.INF


## A sheet left: its cells go at the next scan.
func remove_cells(list: Dictionary) -> void:
	for name_: String in list:
		index.erase(name_)
	_scan_at = Vector3.INF


# ------------------------------------------------------------------ far cells (main thread)

func _build_far(c: Cell) -> void:
	c.far = Node3D.new()
	c.far.name = "Far"
	var data := read_cell(_path(c.key, "far"), FAR_MAGIC)
	if not data.is_empty():
		for d: Dictionary in data["info"]["meshes"]:
			var mesh := ArrayMesh.new()
			mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, mesh_arrays(d, data["bin"], data["info"]["raw"]))
			mesh.surface_set_material(0, map.materials.get(d["material"], map.materials["props_vc"]))
			var mi := MeshInstance3D.new()
			mi.name = d["name"]
			mi.mesh = mesh
			mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
			c.far.add_child(mi)
	c.far.visible = c.state != READY
	c.root.add_child(c.far)
	stats["far"] += 1


# ------------------------------------------------------------------ near cells: the worker's part

## Runs on a worker thread: everything that needs no scene and no other node.
func _thread_load(key: Vector2i) -> void:
	var t0 := Time.get_ticks_usec()
	var out := _prepare(key)
	out["ms"] = (Time.get_ticks_usec() - t0) / 1000.0
	_mutex.lock()
	_done[key] = out
	_mutex.unlock()


func _prepare(key: Vector2i) -> Dictionary:
	var data := read_cell(_path(key, "near"), NEAR_MAGIC)
	if data.is_empty():
		return {}
	var info: Dictionary = data["info"]
	var bin: PackedByteArray = data["bin"]
	var meshes := []
	for d: Dictionary in info["meshes"]:
		# arrays only: a mesh is a rendering-server object, and those are made on the main thread
		var arr := mesh_arrays(d, bin, info["raw"])
		var faces := PackedVector3Array()
		if d.get("collide", "none") == "trimesh":
			var v: PackedVector3Array = arr[Mesh.ARRAY_VERTEX]
			var ix: PackedInt32Array = arr[Mesh.ARRAY_INDEX]
			faces.resize(ix.size())
			for k in ix.size():
				faces[k] = v[ix[k]]
		var c: Array = d["aabb"]
		meshes.append({"d": d, "arrays": arr, "faces": faces,
				"centre": Vector3(c[0] + c[3] * 0.5, c[1] + c[4] * 0.5, c[2] + c[5] * 0.5)})
	# props: one MultiMesh buffer per prop and 160 m group; colliders by group
	var groups := []
	var solid := {}
	var smash := []
	var inst: Dictionary = info.get("instances", {})
	for prop_name: String in inst:
		var rows: Array = inst[prop_name]
		if prop_name in SoftCourse.SKIPPED_PROPS or Crowd.is_person(prop_name):
			continue
		if SoftCourse.is_smashable(prop_name):
			smash.append([prop_name, rows])
			continue
		var by := {}
		for e: Array in rows:
			var g := Vector2i(int(floor(e[0] / CHUNK)), int(floor(e[2] / CHUNK)))
			if not by.has(g):
				by[g] = []
			by[g].append(e)
		var col: Dictionary = (map.manifest.get(prop_name, {}) as Dictionary).get("collision", {"type": "none"})
		var has_col: bool = col.get("type", "none") != "none"
		for g: Vector2i in by:
			var list: Array = by[g]
			groups.append({"prop": prop_name, "g": g, "count": list.size(), "buffer": _buffer(list)})
			if has_col:
				if not solid.has(g):
					solid[g] = []
				for e: Array in list:
					solid[g].append([col, e])
	var sg := {}
	for r: Dictionary in info["raw"]:
		if r["name"] == "surface_grid":
			sg = {"bytes": bin.slice(r["offset"], r["offset"] + r["bytes"]),
					"dims": Vector2i(int(r["shape"][1]), int(r["shape"][0])), "cell": r["cell"], "codes": r["codes"]}
	return {"meshes": meshes, "groups": groups, "solid": solid, "smash": smash,
			"boxes": info.get("collision_boxes", []), "surface": sg}


## MultiMesh.buffer rows (basis rows and origin, 12 floats) for instance rows [x, y, z, yaw, scale].
static func _buffer(list: Array) -> PackedFloat32Array:
	var buf := PackedFloat32Array()
	buf.resize(list.size() * 12)
	var o := 0
	for e: Array in list:
		var sc: float = e[4]
		var c := cos(e[3]) * sc
		var s := sin(e[3]) * sc
		buf[o] = c
		buf[o + 1] = 0.0
		buf[o + 2] = s
		buf[o + 3] = e[0]
		buf[o + 4] = 0.0
		buf[o + 5] = sc
		buf[o + 6] = 0.0
		buf[o + 7] = e[1]
		buf[o + 8] = -s
		buf[o + 9] = 0.0
		buf[o + 10] = c
		buf[o + 11] = e[2]
		o += 12
	return buf


# ------------------------------------------------------------------ near cells: the main thread's part

## The job list that puts prepared `data` into the scene: roads first, then the ground from the
## focus outwards, walls and rails, colliders of props, the props themselves.
func _plan(c: Cell, data: Dictionary) -> void:
	stats["thread_ms"] += float(data.get("ms", 0.0))
	if data.is_empty() or not c.wanted:
		c.state = NONE
		return
	c.state = ATTACHING
	c.near = Node3D.new()
	c.near.name = "Near"
	c.root.add_child(c.near)
	c.surface = data["surface"]
	var p := _last_focus - c.root.position if _last_focus != Vector3.INF else Vector3.ZERO
	var meshes: Array = data["meshes"]
	meshes.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		var ra: bool = a["d"]["material"] == "road"
		var rb: bool = b["d"]["material"] == "road"
		if ra != rb:
			return ra
		return (a["centre"] as Vector3).distance_squared_to(p) < (b["centre"] as Vector3).distance_squared_to(p))
	for m: Dictionary in meshes:
		c.jobs.append(_job_mesh.bind(c, m))
	var boxes: Array = data["boxes"]
	for a in range(0, boxes.size(), SHAPES_STEP):
		c.jobs.append(_job_boxes.bind(c, boxes.slice(a, a + SHAPES_STEP)))
	var solid: Dictionary = data["solid"]
	for g: Vector2i in solid:
		var list: Array = solid[g]
		for a in range(0, list.size(), SHAPES_STEP):
			c.jobs.append(_job_shapes.bind(c, g, list.slice(a, a + SHAPES_STEP)))
	c.smash = data["smash"]
	c.jobs.append(_build_smashables.bind(c))
	for grp: Dictionary in data["groups"]:
		c.jobs.append(_job_group.bind(c, grp))
	c.jobs.append(_job_ready.bind(c))


func _job_mesh(c: Cell, m: Dictionary) -> void:
	var d: Dictionary = m["d"]
	var mesh := ArrayMesh.new()
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, m["arrays"])
	var mat_key: String = d["material"]
	var mat: Material = map.materials.get(mat_key, map.materials["props_vc"])
	if mat_key == "road":
		mat = map._road_material(float(d["half_width"]))
	mesh.surface_set_material(0, mat)
	var mi := MeshInstance3D.new()
	mi.name = d["name"]
	mi.mesh = mesh
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF if mat_key in ["road", "lot"] \
			else GeometryInstance3D.SHADOW_CASTING_SETTING_ON
	# no margins: a chunk that arrives inside the margin band of its two versions would show
	# neither (each waits to be clearly on its own side), and the distant ground shows through
	var vis: Array = d.get("visibility", [0.0, 0.0])
	if float(vis[0]) > 0.0:
		mi.visibility_range_begin = float(vis[0])
	if float(vis[1]) > 0.0:
		mi.visibility_range_end = float(vis[1])
	c.near.add_child(mi)
	var faces: PackedVector3Array = m["faces"]
	if faces.is_empty():
		return
	# a body of its own, complete before it enters the scene: a shape added to a body that is
	# already there makes the physics engine rebuild the whole body
	var shape := ConcavePolygonShape3D.new()
	shape.set_faces(faces)
	var body := StaticBody3D.new()
	body.collision_layer = MapWorld.LAYER_WORLD
	body.collision_mask = 0
	if mat_key == "terrain":
		body.set_script(TerrainBodyScript)
		body.name = "TerrainBody_%s" % d["name"]
		body.set_meta(&"surface", &"grass")
		if not c.surface.is_empty():
			body.setup(c.surface["bytes"], c.surface["dims"], Vector2(c.root.position.x, c.root.position.z),
					c.surface["cell"], c.surface["codes"])
		c.grounds.append(body)
	else:
		body.name = "%s_body" % d["name"]
		body.set_meta(&"surface", StringName(d.get("surface", "tarmac")))
	var cs := CollisionShape3D.new()
	cs.shape = shape
	body.add_child(cs)
	c.near.add_child(body)


## Guardrails, bridge rails, tunnel and retaining walls: the rigid Barriers of this cell.
func _job_boxes(c: Cell, boxes: Array) -> void:
	var body := StaticBody3D.new()
	body.name = "Barriers"
	body.collision_layer = MapWorld.LAYER_PROPS
	body.collision_mask = 0
	body.set_meta(&"surface", &"tarmac")
	for b: Array in boxes:
		var shape := BoxShape3D.new()
		shape.size = Vector3(b[3], b[4], b[5])
		var owner_id := body.create_shape_owner(body)
		body.shape_owner_add_shape(owner_id, shape)
		body.shape_owner_set_transform(owner_id, Transform3D(Basis(Vector3.UP, b[6]), Vector3(b[0], b[1], b[2])))
	c.near.add_child(body, true)


func _job_shapes(c: Cell, g: Vector2i, list: Array) -> void:
	var body := StaticBody3D.new()
	body.name = "PropBody_%d_%d" % [g.x, g.y]
	body.collision_layer = MapWorld.LAYER_PROPS
	body.collision_mask = 0
	body.set_meta(&"surface", &"dirt")
	for item: Array in list:
		map._add_prop_shapes(body, item[0], item[1])
	c.near.add_child(body, true)


func _job_group(c: Cell, grp: Dictionary) -> void:
	var prop_name: String = grp["prop"]
	var mesh: Mesh = _props.get(prop_name)
	if mesh == null:
		return
	var m: Dictionary = map.manifest.get(prop_name, {})
	var cat: String = m.get("category", "vegetation")
	var view: Array = MapWorld.CATEGORY_VIEW.get(cat, [600.0, true])
	var vis_end: float = view[0]
	if cat == "rock" and (m.get("size", [1, 1, 1])[0] as float) > 6.0:
		vis_end = 0.0
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	mm.mesh = mesh
	mm.instance_count = grp["count"]
	mm.buffer = grp["buffer"]
	var mmi := MultiMeshInstance3D.new()
	var g: Vector2i = grp["g"]
	mmi.name = "%s_%d_%d" % [prop_name, g.x, g.y]
	mmi.multimesh = mm
	mmi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_ON if view[1] else GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	if vis_end > 0.0:
		mmi.visibility_range_end = vis_end
		mmi.visibility_range_end_margin = vis_end * 0.15
		mmi.visibility_range_fade_mode = GeometryInstance3D.VISIBILITY_RANGE_FADE_SELF
	c.near.add_child(mmi)


## The props a car breaks (corner signs): SoftCourse keeps them in scene coordinates, so their
## MultiMeshes stand apart from the cell's frame and are made again when the origin moves.
func _build_smashables(c: Cell) -> void:
	var o := c.root.position
	for item: Array in c.smash:
		var prop_name: String = item[0]
		var rows: Array = item[1]
		var mesh: Mesh = _props.get(prop_name)
		if mesh == null:
			continue
		var m: Dictionary = map.manifest.get(prop_name, {})
		var view: Array = MapWorld.CATEGORY_VIEW.get(m.get("category", "roadside"), [600.0, true])
		var mm := MultiMesh.new()
		mm.transform_format = MultiMesh.TRANSFORM_3D
		mm.mesh = mesh
		mm.instance_count = rows.size()
		var scene_rows := []
		for k in rows.size():
			var e: Array = rows[k]
			var w := [e[0] + o.x, e[1], e[2] + o.z, e[3], e[4]]
			scene_rows.append(w)
			var sc: float = e[4]
			mm.set_instance_transform(k, Transform3D(Basis(Vector3.UP, e[3]).scaled(Vector3(sc, sc, sc)),
					Vector3(w[0], w[1], w[2])))
		var mmi := MultiMeshInstance3D.new()
		mmi.name = "%s_soft" % prop_name
		mmi.top_level = true
		mmi.multimesh = mm
		if float(view[0]) > 0.0:
			mmi.visibility_range_end = view[0]
		c.near.add_child(mmi)
		mmi.global_transform = Transform3D.IDENTITY
		c.smash_nodes.append(mmi)
		for k in rows.size():
			map.soft_course.add_smashable(prop_name, mesh, mm, k, scene_rows[k], m)


func _drop_smashables(c: Cell) -> void:
	for mmi in c.smash_nodes:
		if is_instance_valid(mmi):
			map.soft_course.forget(mmi.multimesh)
			mmi.queue_free()
	c.smash_nodes.clear()


func _job_ready(c: Cell) -> void:
	c.state = READY
	if c.far != null:
		c.far.visible = false
	stats["loads"] += 1
	var n := 0
	for o: Cell in cells.values():
		if o.state == READY:
			n += 1
	stats["peak_near"] = maxi(stats["peak_near"], n)
	cell_ready.emit(c.key)


# ------------------------------------------------------------------ all at once

## Builds every near cell within `radius` of scene point `p` before returning.
func load_blocking(p: Vector3, radius: float = 700.0) -> void:
	_last_focus = p
	_scan_at = p
	_velocity = Vector3.ZERO
	_scan(p, p)
	for c in _order:
		if c.has_far and c.far == null:
			_build_far(c)
	for c: Cell in cells.values():
		if c.has_near and _distance(c.key, p) <= radius:
			_finish(c)


## Builds every cell of the place, near and far (tools; a place of this size only).
func load_all_blocking() -> void:
	for name_: String in index.keys():
		var key := Vector2i(int(name_.get_slice("_", 0)), int(name_.get_slice("_", 1)))
		var c: Cell = cells.get(key)
		if c == null:
			c = _make(key)
		if c.has_far and c.far == null:
			_build_far(c)
		if c.has_near:
			_finish(c)


func _finish(c: Cell) -> void:
	c.wanted = true
	if c.state == READY:
		return
	if c.state == LOADING:
		_take(c)
	elif c.state == NONE:
		_plan(c, _prepare(c.key))
	while c.state == ATTACHING and not c.jobs.is_empty():
		(c.jobs.pop_front() as Callable).call()


## True when the cell under scene point `p` has its colliders.
func ready_at(p: Vector3) -> bool:
	var local := map.pack_xz(p)
	var c: Cell = cells.get(Vector2i(int(floor((local.x - corner_x) / size)), int(floor((local.y - corner_z) / size))))
	return c != null and (c.state == READY or not c.has_near)


func near_count() -> int:
	var n := 0
	for c: Cell in cells.values():
		if c.state == READY:
			n += 1
	return n


## MapWorld moved the scene's origin by `delta`: every cell stands delta nearer.
func on_origin_shift(delta: Vector3) -> void:
	for c: Cell in cells.values():
		c.root.position = map.scene_pos(corner_x + c.key.x * size, corner_z + c.key.y * size)
		for body in c.grounds:
			body.origin = Vector2(c.root.position.x, c.root.position.z)
		if c.state == READY or not c.smash_nodes.is_empty():
			_drop_smashables(c)
			_build_smashables(c)
	if _last_focus != Vector3.INF:
		_last_focus -= delta
	if _scan_at != Vector3.INF:
		_scan_at -= delta
