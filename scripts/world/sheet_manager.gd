class_name SheetManager
extends Node
## Japan on demand (docs/JAPAN.md). The country is one plane (a Lambert projection) cut into
## 1 km cells; a sheet is 4 x 4 of them. This node keeps the sheets around the focus there:
## it asks the compiler (tools/mapgen/japan.py, a process of its own) for a sheet that is not on
## disk yet, and once a sheet is there it hands its cells to the CellStreamer, its routes to
## MapWorld and its season grid to the atlas the shaders read. Beyond the sheets it shows
## horizon tiles (16 km, 100 m ground from the same compiler), hiding the part of one under a
## sheet that is built. If the car gets to ground that is not built yet, time stands still
## until it is (`hold`).

signal status(text: String)

## Sheets nearer than this to the focus (or to where it will be in AHEAD_TIME s) are baked and kept ready.
const BAKE_RADIUS := 3000.0
const AHEAD_TIME := 20.0
const AHEAD_RADIUS := 1500.0
## A sheet further than this from the focus gives up its cells and routes.
const KEEP_RADIUS := 7000.0
const HORIZON_RADIUS := 18000.0
const MAX_BAKES := 2
const ATLAS_SHEETS := 3
const HOLD_LOOK := 1.5 # s of travel ahead that must be built
const SPAWNING := -2 # a process id not known yet
const SHIP_DIR := "res://assets/maps/japan" # the maps that come with the game

enum { NONE, BAKING, READING, READY, FAILED }

class Sheet:
	var key: Vector2i
	var state: int = NONE
	var pid: int = -1
	var since: int = 0
	var info: Dictionary = {}
	var routes: Array[String] = []
	var season: Image
	var water: Array = []
	var task: int = -1
	var prepared: Dictionary = {}

var map: MapWorld
var streamer: CellStreamer
var root_dir: String = ""
var cell: float = 1000.0
var sheet_size: float = 4000.0
var horizon_size: float = 16000.0
var version: int = 1
var sheets: Dictionary = {} ## Vector2i -> Sheet
var horizon: Dictionary = {} ## Vector2i -> Node3D, or the pid (int) of its bake
var holding: bool = false
## Why the last sheet that failed did (the compiler's own words), for the player.
var last_error: String = ""
## bakes: sheets the compiler was asked for; bake_s: the longest one took; holds: times the car had to wait.
var stats := {"bakes": 0, "bake_s": 0.0, "holds": 0, "hold_s": 0.0, "sheets": 0, "failed": 0}

var _uv: String = ""
var _memgate: String = ""
var _script: String = ""
var _season_cell: float = 16.0
var _next_scan: int = 0
var _atlas_at := Vector2i(1 << 30, 0)
var _atlas_dirty: bool = true
var _atlas_tex: ImageTexture
var _hold_since: int = 0
var _closing: bool = false


func setup(world: MapWorld) -> void:
	map = world
	streamer = world.streamer
	var j: Dictionary = map.info["japan"]
	cell = float(j["cell"])
	sheet_size = cell * float(j["sheet_cells"])
	horizon_size = sheet_size * float(j["horizon_sheets"])
	version = int(j["sheet_version"])
	_season_cell = float(j["season_cell"])
	root_dir = store_dir()
	DirAccess.make_dir_recursive_absolute(root_dir)
	_script = ProjectSettings.globalize_path("res://tools/mapgen/japan.py")
	var home := OS.get_environment("HOME")
	for p: String in [home.path_join(".local/bin/uv"), "/opt/homebrew/bin/uv", "/usr/local/bin/uv", home.path_join(".cargo/bin/uv")]:
		if FileAccess.file_exists(p):
			_uv = p
			break
	if FileAccess.file_exists(home.path_join(".cargo/bin/memgate")):
		_memgate = home.path_join(".cargo/bin/memgate")
	if _uv == "" or not FileAccess.file_exists(_script):
		push_warning("SheetManager: no compiler here (uv or tools/mapgen/japan.py missing): only sheets already in %s can be driven" % root_dir)


## Where the sheets and horizon tiles are kept. Run from the project folder, that is the
## game's own assets/maps/japan (they ship with the game); an exported game cannot write there
## and keeps what it builds in the user folder (it reads the ones it shipped with all the same).
static func store_dir() -> String:
	if OS.has_feature("editor"):
		return ProjectSettings.globalize_path(SHIP_DIR)
	return OS.get_user_data_dir().path_join("japan")


## The folder of sheets/<i>_<j>, or the file horizon/<i>_<j>.hrz: the one shipped with an
## exported game if it has one, else where this game writes.
static func stored(rel: String, probe: String = "") -> String:
	if not OS.has_feature("editor") and FileAccess.file_exists(SHIP_DIR.path_join(rel).path_join(probe)):
		return SHIP_DIR.path_join(rel)
	return store_dir().path_join(rel)


## Stops a sheet's compiler: the process started (memgate, when it is there) and the ones under
## it (uv, python), which outlive it otherwise. They all carry the sheet's arguments.
func _stop_bake(s: Sheet) -> void:
	OS.kill(s.pid)
	OS.create_process("/usr/bin/pkill", PackedStringArray(["-f", "--", "japan.py --sheet %d %d --out" % [s.key.x, s.key.y]]))


## The last line of a sheet's log that starts with `mark` ("STEP ": what the compiler is doing;
## "FAILED ": why it gave up), without the mark; "" when there is none.
func _log_line(key: Vector2i, mark: String) -> String:
	var path := _dir(key).path_join("bake.log")
	if not FileAccess.file_exists(path):
		return ""
	var lines := FileAccess.get_file_as_string(path).split("\n", false)
	for i in range(lines.size() - 1, -1, -1):
		if lines[i].begins_with(mark):
			return lines[i].substr(mark.length()).strip_edges()
		if lines[i].begins_with("STEP ") or lines[i].begins_with("FAILED "):
			return "" # the last word is another kind
	return ""


## What the compiler is doing now, for the loading card: the newest step of the sheets in the making.
func _step_now() -> String:
	for s: Sheet in sheets.values():
		if s.state == BAKING:
			var line := _log_line(s.key, "STEP ")
			if line != "":
				return line
	return ""


func _exit_tree() -> void:
	if holding:
		Engine.time_scale = 1.0
	for s: Sheet in sheets.values():
		if s.state == READING:
			WorkerThreadPool.wait_for_task_completion(s.task)
		if s.state == BAKING and s.pid > 0:
			_stop_bake(s)
	for v: Variant in horizon.values():
		if v is int and int(v) > 0:
			OS.kill(int(v))
	_closing = true


## Plane coordinates [x, z] of a latitude and longitude (the compiler's geo.Lambert.xz).
static func project(p: Dictionary, lat: float, lon: float) -> Array:
	var e: float = p["e"]
	var phi := deg_to_rad(lat)
	var es := e * sin(phi)
	var t := tan(PI / 4.0 - phi / 2.0) / pow((1.0 - es) / (1.0 + es), e / 2.0)
	var rho: float = float(p["af"]) * pow(t, float(p["n"]))
	var th: float = float(p["n"]) * deg_to_rad(lon - float(p["lon0"]))
	return [rho * sin(th), -(float(p["rho0"]) - rho * cos(th))]


## The named starts of the Japan pack, for a menu: [{id, title, jp, lat, lon, rough, ready}] in
## the descriptor's order. `rough`: marked experimental there; `ready`: the sheet under the start
## is baked, by this version of the compiler (anything else is built on the first visit).
static func places() -> Array[Dictionary]:
	var out: Array[Dictionary] = []
	var path := MapWorld.pack_json("japan")
	if not FileAccess.file_exists(path):
		return out
	var cfg: Variant = JSON.parse_string(FileAccess.get_file_as_string(path))
	if typeof(cfg) != TYPE_DICTIONARY or not (cfg as Dictionary).has("japan"):
		return out
	var j: Dictionary = cfg["japan"]
	var size := float(j["cell"]) * float(j["sheet_cells"])
	var starts: Dictionary = j["starts"]
	for id: String in starts:
		var s: Dictionary = starts[id]
		var lat := float(s["at"][0])
		var lon := float(s["at"][1])
		var xz := project(j["projection"], lat, lon)
		var sheet := stored("sheets/%d_%d" % [int(floor(float(xz[0]) / size)), int(floor(float(xz[1]) / size))], "sheet.json").path_join("sheet.json")
		var ready := false
		if FileAccess.file_exists(sheet):
			var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(sheet))
			ready = typeof(parsed) == TYPE_DICTIONARY and int((parsed as Dictionary).get("version", 0)) == int(j["sheet_version"])
		out.append({"id": id, "title": str(s["title"]), "jp": str(s["jp"]), "lat": lat, "lon": lon,
				"rough": bool(s.get("rough", false)), "ready": ready})
	return out


# ------------------------------------------------------------------ sheets

func _sheet(key: Vector2i) -> Sheet:
	var s: Sheet = sheets.get(key)
	if s == null:
		s = Sheet.new()
		s.key = key
		sheets[key] = s
	return s


func _dir(key: Vector2i) -> String:
	return stored("sheets/%d_%d" % [key.x, key.y], "sheet.json")


## Horizontal distance from pack point (x, z) to a sheet's square.
func _distance(key: Vector2i, x: float, z: float) -> float:
	var dx := maxf(maxf(key.x * sheet_size - x, x - (key.x + 1) * sheet_size), 0.0)
	var dz := maxf(maxf(key.y * sheet_size - z, z - (key.y + 1) * sheet_size), 0.0)
	return sqrt(dx * dx + dz * dz)


func _around(x: float, z: float, radius: float) -> Array[Vector2i]:
	var out: Array[Vector2i] = []
	var r := int(ceil(radius / sheet_size))
	var ci := int(floor(x / sheet_size))
	var cj := int(floor(z / sheet_size))
	for j in range(cj - r, cj + r + 1):
		for i in range(ci - r, ci + r + 1):
			if _distance(Vector2i(i, j), x, z) <= radius:
				out.append(Vector2i(i, j))
	return out


## Gets sheet `key` going: taken from disk if it is there, else asked of the compiler.
func _want(key: Vector2i) -> void:
	var s := _sheet(key)
	if s.state != NONE:
		return
	if _on_disk(key):
		_register(s)
		return
	var bakes := 0
	for o: Sheet in sheets.values():
		if o.state == BAKING:
			bakes += 1
	if bakes >= MAX_BAKES or _uv == "":
		if _uv == "":
			s.state = FAILED
		return
	# the compiler is started from a worker thread: starting a process stalls the caller for
	# tens of milliseconds
	s.pid = SPAWNING
	s.since = Time.get_ticks_msec()
	s.state = BAKING
	stats["bakes"] += 1
	var args := ["--sheet", str(key.x), str(key.y), "--out", root_dir, "--log", _dir(key).path_join("bake.log")]
	WorkerThreadPool.add_task(func() -> void: _started.call_deferred(key, _spawn(args)))


func _started(key: Vector2i, pid: int) -> void:
	var s: Sheet = sheets.get(key)
	if s != null and s.state == BAKING:
		s.pid = pid
		if pid <= 0:
			s.state = FAILED


func _on_disk(key: Vector2i) -> bool:
	var path := _dir(key).path_join("sheet.json")
	if not FileAccess.file_exists(path):
		return false
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(path))
	return typeof(parsed) == TYPE_DICTIONARY and int((parsed as Dictionary).get("version", 0)) == version


func _spawn(args: Array) -> int:
	# osmium: only read when a region's map data has to be indexed first (lib/osmlocal.py)
	var run := ["run", "--quiet", "--with", "numpy", "--with", "pillow", "--with", "osmium", "python", _script] + args
	if _memgate != "":
		return OS.create_process(_memgate, PackedStringArray(["--", _uv] + run))
	return OS.create_process(_uv, PackedStringArray(run))


## A baked sheet joins the world. Reading it (the descriptor, the routes' tracks, the season
## grid) is done on a worker thread, or at once when `now`; _join then takes a moment.
func _register(s: Sheet, now: bool = false) -> void:
	var ox := map.origin_x
	var oz := map.origin_z
	if now:
		s.prepared = _read(s.key, ox, oz)
		_join(s)
		return
	s.state = READING
	s.task = WorkerThreadPool.add_task(func() -> void: s.prepared = _read(s.key, ox, oz), false,
			"sheet %d_%d" % [s.key.x, s.key.y])


## Runs on a worker thread: everything of a sheet that needs no scene. Tracks come in scene
## coordinates for the origin (ox, oz) handed in (_join moves them on if it has moved since).
func _read(key: Vector2i, ox: float, oz: float) -> Dictionary:
	var d := _dir(key)
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(d.path_join("sheet.json")))
	if typeof(parsed) != TYPE_DICTIONARY:
		return {}
	var info: Dictionary = parsed
	var bin := FileAccess.get_file_as_bytes(d.path_join("sheet.bin"))
	var raws := {}
	for r: Dictionary in info.get("raw", []):
		raws[r["name"]] = r
	var routes := {}
	var src: Dictionary = info.get("routes", {})
	for id: String in src:
		var r: Dictionary = src[id]
		var raw: Dictionary = raws.get(r["track"], {})
		if raw.is_empty():
			continue
		var t := Track.new()
		t.setup(bin.slice(raw["offset"], raw["offset"] + raw["bytes"]).to_float32_array(), r["road"], false)
		t.shift(Vector3(ox - float(info["corner"][0]), 0.0, oz - float(info["corner"][1])))
		routes[id] = {"track": t, "json": r}
	var season: Image = null
	var sg: Dictionary = raws.get("season_grid", {})
	if not sg.is_empty():
		var dims: Array = sg["dims"]
		season = Image.create_from_data(int(dims[0]), int(dims[1]), false, Image.FORMAT_RGB8,
				bin.slice(sg["offset"], sg["offset"] + sg["bytes"]))
	return {"info": info, "routes": routes, "season": season, "ox": ox, "oz": oz}


func _join(s: Sheet) -> void:
	var t0 := Time.get_ticks_usec()
	var data := s.prepared
	s.prepared = {}
	if data.is_empty():
		s.state = FAILED
		return
	s.info = data["info"]
	var cx := float(s.info["corner"][0])
	var cz := float(s.info["corner"][1])
	var at := map.scene_pos(cx, cz) # the sheet's corner in the scene
	var moved := Vector3(map.origin_x - float(data["ox"]), 0.0, map.origin_z - float(data["oz"])) # the origin, since the read
	var prepared: Dictionary = data["routes"]
	for id: String in prepared:
		var r: Dictionary = prepared[id]["json"]
		var t: Track = prepared[id]["track"]
		if moved != Vector3.ZERO:
			t.shift(moved)
		var sp: Dictionary = r["spawn"]
		var st: Dictionary = r["road"]["start"]
		var cps: Array[Dictionary] = []
		var name_ := "%d_%d/%s" % [s.key.x, s.key.y, id]
		map.routes[name_] = {
			"id": name_, "track": t, "closed": false,
			"spawn": Transform3D(Basis(Vector3.UP, sp["yaw"]), Vector3(sp["pos"][0], sp["pos"][1], sp["pos"][2]) + at),
			"start_line": Transform3D(Basis(Vector3.UP, st["yaw"]), Vector3(st["pos"][0], st["pos"][1], st["pos"][2]) + at),
			"checkpoints": cps, "arrival": Transform3D(), "arrival_radius": 0.0, "arrival_progress": 0.0,
			"finish_stop": Transform3D(), "season": r.get("season", ""), "atmosphere": r.get("atmosphere", ""),
			"name": r.get("name", ""),
		}
		s.routes.append(name_)
	s.season = data["season"]
	for w: Dictionary in s.info.get("water", []):
		var poly := PackedVector2Array()
		for p: Array in w["poly"]:
			poly.append(Vector2(float(p[0]) + cx, float(p[1]) + cz)) # pack coordinates (float32: fine for a shore)
		s.water.append({"level": float(w["level"]), "poly": poly})
	streamer.add_cells(s.info["cells"]["list"], _dir(s.key).path_join("cells"))
	s.state = READY
	stats["sheets"] += 1
	_atlas_dirty = true
	_cover(s.key, true)
	stats["join_ms"] = maxf(stats.get("join_ms", 0.0), (Time.get_ticks_usec() - t0) / 1000.0)


func _unregister(s: Sheet) -> void:
	streamer.remove_cells(s.info["cells"]["list"])
	for id in s.routes:
		map.routes.erase(id)
	_cover(s.key, false)
	sheets.erase(s.key)
	_atlas_dirty = true


## Bakes that ended: their sheets are registered, or marked failed.
func _poll() -> void:
	for s: Sheet in sheets.values():
		if s.state == READING and WorkerThreadPool.is_task_completed(s.task):
			WorkerThreadPool.wait_for_task_completion(s.task)
			_join(s)
			continue
		if s.state != BAKING or s.pid == SPAWNING or OS.is_process_running(s.pid):
			continue
		var took := (Time.get_ticks_msec() - s.since) / 1000.0
		if _on_disk(s.key):
			stats["bake_s"] = maxf(stats["bake_s"], took)
			_register(s)
		else:
			s.state = FAILED
			stats["failed"] += 1
			last_error = _log_line(s.key, "FAILED ")
			push_error("SheetManager: the compiler did not make sheet %d_%d (%.0f s); see %s" % [s.key.x, s.key.y, took,
					_dir(s.key).path_join("bake.log")])
	for key: Vector2i in horizon.keys():
		var v: Variant = horizon[key]
		if v is int and int(v) > 0 and not OS.is_process_running(int(v)):
			horizon.erase(key)
			_load_horizon(key)


## Every sheet within `radius` of pack point (x, z) built before going on (the start of a drive).
func ensure_ready(x: float, z: float, radius: float) -> void:
	var t0 := Time.get_ticks_msec()
	var said := -1
	while true:
		var pending := 0
		for key in _around(x, z, radius):
			_want(key)
			var st := _sheet(key).state
			if st == BAKING or st == NONE or st == READING:
				pending += 1
		_poll()
		if pending == 0:
			break
		var secs := (Time.get_ticks_msec() - t0) / 1000
		if secs != said:
			said = secs
			var doing := _step_now()
			status.emit("%s (%d to go, %d s)" % [doing if doing != "" else "Building the map", pending, secs])
		await get_tree().create_timer(0.25, true, false, true).timeout
	_scan(x, z, x, z)
	_update_atlas(x, z)


func _process(_delta: float) -> void:
	var p := streamer._focus()
	if p == Vector3.INF:
		return
	var now := Time.get_ticks_msec()
	var at := map.pack_xz(p)
	if now >= _next_scan:
		_next_scan = now + 400
		var v := streamer._velocity
		_scan(at.x, at.y, at.x + v.x * AHEAD_TIME, at.y + v.z * AHEAD_TIME)
		_poll()
		_update_atlas(at.x, at.y)
	_hold_check()


## Which sheets are wanted now (nearest first), which may go, which horizon tiles to have.
func _scan(x: float, z: float, ax: float, az: float) -> void:
	var want: Array[Vector2i] = _around(x, z, BAKE_RADIUS)
	for key in _around(ax, az, AHEAD_RADIUS):
		if not key in want:
			want.append(key)
	want.sort_custom(func(a: Vector2i, b: Vector2i) -> bool: return _distance(a, x, z) < _distance(b, x, z))
	for key in want:
		_want(key)
	for s: Sheet in sheets.values():
		if s.key in want:
			continue
		if s.state == READY and _distance(s.key, x, z) > KEEP_RADIUS:
			_unregister(s)
		elif s.state == FAILED or s.state == NONE:
			sheets.erase(s.key) # asked again when it is wanted again
	# horizon tiles
	var r := int(ceil(HORIZON_RADIUS / horizon_size))
	var hi := int(floor(x / horizon_size))
	var hj := int(floor(z / horizon_size))
	for j in range(hj - r, hj + r + 1):
		for i in range(hi - r, hi + r + 1):
			var key := Vector2i(i, j)
			var dx := maxf(maxf(i * horizon_size - x, x - (i + 1) * horizon_size), 0.0)
			var dz := maxf(maxf(j * horizon_size - z, z - (j + 1) * horizon_size), 0.0)
			if sqrt(dx * dx + dz * dz) <= HORIZON_RADIUS and not horizon.has(key):
				_want_horizon(key)
	for key: Vector2i in horizon.keys():
		if horizon[key] is Node3D:
			var dx := maxf(maxf(key.x * horizon_size - x, x - (key.x + 1) * horizon_size), 0.0)
			var dz := maxf(maxf(key.y * horizon_size - z, z - (key.y + 1) * horizon_size), 0.0)
			if sqrt(dx * dx + dz * dz) > HORIZON_RADIUS * 1.5:
				(horizon[key] as Node3D).queue_free()
				horizon.erase(key)


## The route whose road passes nearest to scene point `p` ("" without any).
func nearest_route(p: Vector3) -> String:
	return map.nearest_route(p)


## Water bodies of the built sheets: [{"level", "poly" (pack x, z)}].
func water_bodies() -> Array:
	var out := []
	for s: Sheet in sheets.values():
		if s.state == READY:
			out.append_array(s.water)
	return out


# ------------------------------------------------------------------ season atlas

## The season grid the shaders and MapWorld.season_at read: the grids of the sheets around the
## focus on one image, ATLAS_SHEETS sheets across, centred on the focus's sheet.
func _update_atlas(x: float, z: float) -> void:
	var c := Vector2i(int(floor(x / sheet_size)), int(floor(z / sheet_size)))
	if c == _atlas_at and not _atlas_dirty:
		return
	_atlas_at = c
	_atlas_dirty = false
	var t0 := Time.get_ticks_usec()
	var n := int(round(sheet_size / _season_cell))
	var half := ATLAS_SHEETS / 2
	var img := Image.create(n * ATLAS_SHEETS, n * ATLAS_SHEETS, false, Image.FORMAT_RGB8)
	img.fill(Color(0.0, 1.0, 0.0)) # summer where nothing is built
	for s: Sheet in sheets.values():
		var d := s.key - c
		if s.state == READY and s.season != null and absi(d.x) <= half and absi(d.y) <= half:
			img.blit_rect(s.season, Rect2i(0, 0, n, n), Vector2i((d.x + half) * n, (d.y + half) * n))
	map.set_season_image(img, (c.x - half) * sheet_size, (c.y - half) * sheet_size, _season_cell)
	stats["atlas_ms"] = maxf(stats.get("atlas_ms", 0.0), (Time.get_ticks_usec() - t0) / 1000.0)


# ------------------------------------------------------------------ horizon

func _horizon_path(key: Vector2i) -> String:
	return stored("horizon").path_join("%d_%d.hrz" % [key.x, key.y]) if OS.has_feature("editor") or not FileAccess.file_exists(
			SHIP_DIR.path_join("horizon/%d_%d.hrz" % [key.x, key.y])) else SHIP_DIR.path_join("horizon/%d_%d.hrz" % [key.x, key.y])


func _want_horizon(key: Vector2i) -> void:
	if FileAccess.file_exists(_horizon_path(key)):
		_load_horizon(key)
		return
	if _uv == "":
		horizon[key] = 0
		return
	for v: Variant in horizon.values():
		if v is int and int(v) != 0:
			return # one at a time
	horizon[key] = SPAWNING
	var args := ["--horizon", str(key.x), str(key.y), "--out", root_dir]
	WorkerThreadPool.add_task(func() -> void: _horizon_started.call_deferred(key, _spawn(args)))


func _horizon_started(key: Vector2i, pid: int) -> void:
	if horizon.get(key) is int:
		horizon[key] = pid if pid > 0 else 0


func _load_horizon(key: Vector2i) -> void:
	var data := CellStreamer.read_cell(_horizon_path(key), CellStreamer.FAR_MAGIC)
	if data.is_empty():
		horizon[key] = 0
		return
	var node := Node3D.new()
	node.name = "Horizon_%d_%d" % [key.x, key.y]
	node.position = map.scene_pos(key.x * horizon_size, key.y * horizon_size)
	for d: Dictionary in data["info"]["meshes"]:
		var mesh := ArrayMesh.new()
		mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, CellStreamer.mesh_arrays(d, data["bin"], []))
		mesh.surface_set_material(0, map.materials.get(d["material"], map.materials["backdrop"]))
		var mi := MeshInstance3D.new()
		mi.name = d["name"]
		mi.mesh = mesh
		mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		node.add_child(mi)
		var part := str(d["name"])
		if part.begins_with("land_"):
			var k := Vector2i(int(part.get_slice("_", 1)), int(part.get_slice("_", 2)))
			var s: Sheet = sheets.get(k)
			mi.visible = s == null or s.state != READY
	streamer.add_child(node)
	horizon[key] = node


## The horizon's ground under sheet `key` hides while the sheet is built.
func _cover(key: Vector2i, covered: bool) -> void:
	var n := int(round(horizon_size / sheet_size))
	var tile: Variant = horizon.get(Vector2i(int(floor(float(key.x) / n)), int(floor(float(key.y) / n))))
	if tile is Node3D:
		var mi := (tile as Node3D).get_node_or_null("land_%d_%d" % [key.x, key.y])
		if mi != null:
			(mi as Node3D).visible = not covered


## MapWorld moved the scene's origin: the horizon follows (the streamer moves its cells).
func on_origin_shift(_delta: Vector3) -> void:
	for key: Vector2i in horizon:
		if horizon[key] is Node3D:
			(horizon[key] as Node3D).position = map.scene_pos(key.x * horizon_size, key.y * horizon_size)


# ------------------------------------------------------------------ hold

## Time stands still while the ground under the car, or where it will be in HOLD_LOOK s, is
## not built (a sheet still baking, a cell still arriving).
func _hold_check() -> void:
	var car := map.origin_focus as RigidBody3D
	if car == null or not is_instance_valid(car):
		return
	var p := car.global_position
	var ahead := p + car.linear_velocity * HOLD_LOOK
	var ok := _built(p) and _built(ahead)
	if not ok and not holding:
		holding = true
		_hold_since = Time.get_ticks_msec()
		stats["holds"] += 1
		Engine.time_scale = 0.0
		status.emit("Building the road ahead")
	elif ok and holding:
		holding = false
		stats["hold_s"] += (Time.get_ticks_msec() - _hold_since) / 1000.0
		Engine.time_scale = 1.0
		status.emit("")


## Every sheet within `radius` of scene point `p` is built (tools).
func built_around(p: Vector3, radius: float) -> bool:
	var at := map.pack_xz(p)
	for key in _around(at.x, at.y, radius):
		var s: Sheet = sheets.get(key)
		if s == null or s.state != READY:
			return false
	return true


## Ground at scene point `p` can be driven on (or never will be: a sheet the compiler could not make).
func _built(p: Vector3) -> bool:
	if streamer.ready_at(p):
		return true
	var at := map.pack_xz(p)
	var s: Sheet = sheets.get(Vector2i(int(floor(at.x / sheet_size)), int(floor(at.y / sheet_size))))
	return s != null and s.state == FAILED
