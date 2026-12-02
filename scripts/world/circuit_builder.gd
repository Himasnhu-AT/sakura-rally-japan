class_name CircuitBuilder
extends RefCounted
## A circuit drawn on the title's drawing board (scripts/ui/screens/circuit_panel.gd), made into
## a world pack by the map compiler: `japan.py --circuit` reads the drawing as its one road and
## makes up the ground (tools/mapgen/lib/drawn.py); the rest is the compiler's own rules, as
## for a real place. The pack is written under user://circuits/<id>/ and driven like any place
## pack (MapWorld.pack_id is its folder). docs/JAPAN.md, "A circuit of your own".
##
## The id is made from the drawing and from the compiler's code (MapCompiler.stamp), so the
## same drawing is built once, and again when the rules that build it have changed.

const DIR := "user://circuits"
const KEEP := 4 ## packs kept (the newest); a pack is some tens of megabytes

var id := ""
var pack := "" ## the pack's folder as the game names it (MapWorld.pack_id)
var pid := 0
var reused := false ## the pack was there already: nothing was started

var _log := ""


static func id_of(drawing: Dictionary) -> String:
	var key := JSON.stringify([MapCompiler.stamp(), drawing.get("points", []), drawing.get("width", 7.0),
			drawing.get("surface", "tarmac"), drawing.get("relief", "hills"), drawing.get("seed", 1)])
	return "c" + key.sha1_text().left(14)


## Starts the build of `drawing` ({title, points: [[x, z] ...] in metres, width, surface, relief,
## seed}). Returns "" when the compiler runs (or the pack is there), else what went wrong.
func start(drawing: Dictionary) -> String:
	id = id_of(drawing)
	pack = DIR.path_join(id)
	var abs_dir := ProjectSettings.globalize_path(pack)
	if FileAccess.file_exists(pack.path_join("map.json")):
		reused = true
		FileAccess.open(pack.path_join("used"), FileAccess.WRITE) # touched: the newest are kept
		return ""
	var why := MapCompiler.missing()
	if why != "":
		return why
	DirAccess.make_dir_recursive_absolute(abs_dir)
	var d := drawing.duplicate()
	d["id"] = id
	var f := FileAccess.open(pack.path_join("drawing.json"), FileAccess.WRITE)
	if f == null:
		return "The drawing could not be written to %s" % abs_dir
	f.store_string(JSON.stringify(d))
	f.close()
	_log = pack.path_join("build.log")
	if FileAccess.file_exists(_log):
		DirAccess.remove_absolute(ProjectSettings.globalize_path(_log))
	pid = MapCompiler.spawn(["--circuit", abs_dir.path_join("drawing.json"), "--out", abs_dir, "--res", pack,
			"--log", ProjectSettings.globalize_path(_log)])
	if pid <= 0:
		return "The map compiler did not start"
	FileAccess.open(pack.path_join("used"), FileAccess.WRITE)
	return ""


func running() -> bool:
	return pid > 0 and OS.is_process_running(pid)


## What the compiler is doing now ("" before its first word).
func step() -> String:
	return _last("STEP ")


## "" when the pack is there, else why it is not (the compiler's last FAILED line).
func result() -> String:
	if FileAccess.file_exists(pack.path_join("map.json")):
		return ""
	var why := _last("FAILED ")
	return why if why != "" else "The map compiler stopped without a map (see %s)" % ProjectSettings.globalize_path(_log)


## Stops a build under way: the process started and the ones under it (uv, python).
func stop() -> void:
	if pid > 0 and OS.is_process_running(pid):
		OS.kill(pid)
		OS.create_process("/usr/bin/pkill", PackedStringArray(["-f", "--", "japan.py --circuit .*%s" % id]))
	pid = 0


func _last(mark: String) -> String:
	if _log == "" or not FileAccess.file_exists(_log):
		return ""
	var lines := FileAccess.get_file_as_string(_log).split("\n", false)
	for i in range(lines.size() - 1, -1, -1):
		var at := lines[i].find(mark)
		if at >= 0:
			return lines[i].substr(at + mark.length()).strip_edges()
	return ""


## Removes all but the KEEP packs used last (never `keep_id`).
static func prune(keep_id: String = "") -> void:
	var found: Array = []
	for name in DirAccess.get_directories_at(DIR):
		var used := DIR.path_join(name).path_join("used")
		found.append([FileAccess.get_modified_time(used) if FileAccess.file_exists(used) else 0, name])
	found.sort_custom(func(a: Array, b: Array) -> bool: return a[0] > b[0])
	for i in range(KEEP, found.size()):
		var name: String = found[i][1]
		if name == keep_id or not name.begins_with("c"):
			continue
		var dir := DIR.path_join(name)
		for f in DirAccess.get_files_at(dir.path_join("cells")):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(dir.path_join("cells").path_join(f)))
		DirAccess.remove_absolute(ProjectSettings.globalize_path(dir.path_join("cells")))
		for f in DirAccess.get_files_at(dir):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(dir.path_join(f)))
		DirAccess.remove_absolute(ProjectSettings.globalize_path(dir))
