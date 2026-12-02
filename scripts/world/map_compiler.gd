class_name MapCompiler
extends RefCounted
## The map compiler (tools/mapgen/japan.py) as the game starts it: where it is and what runs it.
## It is a Python program run with uv, which brings Python and the packages it needs; memgate
## queues it when it is installed. Run from the project, the compiler is the project's own.
## An exported game carries a copy beside its pack (tools/release/package-macos.sh puts
## tools/mapgen in the bundle's Resources), enough to build a drawn circuit (CircuitBuilder);
## the sheets of Japan need the map data too, which only the project folder has (SheetManager).

static var _looked := false
static var _uv := ""
static var _memgate := ""
static var _script := ""


static func _look() -> void:
	if _looked:
		return
	_looked = true
	var home := OS.get_environment("HOME")
	for p: String in [home.path_join(".local/bin/uv"), "/opt/homebrew/bin/uv", "/usr/local/bin/uv", home.path_join(".cargo/bin/uv")]:
		if FileAccess.file_exists(p):
			_uv = p
			break
	if FileAccess.file_exists(home.path_join(".cargo/bin/memgate")):
		_memgate = home.path_join(".cargo/bin/memgate")
	var exe := OS.get_executable_path().get_base_dir()
	var places: Array[String] = []
	if OS.has_feature("editor"):
		places.append(ProjectSettings.globalize_path("res://tools/mapgen/japan.py"))
	places.append(exe.path_join("../Resources/tools/mapgen/japan.py").simplify_path())
	places.append(exe.path_join("tools/mapgen/japan.py"))
	for p in places:
		if FileAccess.file_exists(p):
			_script = p
			break


## The compiler's main file ("" when this game has none).
static func script_path() -> String:
	_look()
	return _script


static func available() -> bool:
	_look()
	return _uv != "" and _script != ""


## What is missing, in words for the player ("" when the compiler can run).
static func missing() -> String:
	_look()
	if _script == "":
		return "This copy of the game has no map compiler (tools/mapgen)."
	if _uv == "":
		return "The map compiler needs uv to run: install it from docs.astral.sh/uv and start the game again."
	return ""


## A number that changes when the compiler's code does: the newest change time of its files.
static func stamp() -> int:
	_look()
	if _script == "":
		return 0
	var root := _script.get_base_dir()
	var newest := 0
	for dir: String in [root, root.path_join("lib"), root.path_join("maps")]:
		for f in DirAccess.get_files_at(dir):
			if f.ends_with(".py"):
				newest = maxi(newest, FileAccess.get_modified_time(dir.path_join(f)))
	return newest


## Starts the compiler with `args` and returns its process id (-1: it did not start).
## `osmium`: also bring the package that indexes a region's map data (the sheets of Japan).
## Starting a process stalls the caller for tens of milliseconds: call it from a worker thread
## where that matters.
static func spawn(args: Array, osmium: bool = false) -> int:
	if not available():
		return -1
	var run := ["run", "--quiet", "--with", "numpy", "--with", "pillow"]
	if osmium:
		run.append_array(["--with", "osmium"])
	# -B: no bytecode files beside the sources (an exported game's are inside its signed bundle)
	run.append_array(["python", "-B", _script])
	run.append_array(args)
	# not through memgate when the game itself runs under it (MEMGATE_JOB_ID): that job's memory
	# cap covers the compiler too, and a second one would wait for a slot the game is holding
	if _memgate != "" and OS.get_environment("MEMGATE_JOB_ID") == "":
		return OS.create_process(_memgate, PackedStringArray(["--", _uv] + run))
	return OS.create_process(_uv, PackedStringArray(run))
