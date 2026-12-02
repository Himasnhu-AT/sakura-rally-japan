extends Control
## Circuit page of the title hub: a drawing board on which a road is drawn, and what the map
## compiler is to make of it (the ground it lies on, its surface and its width). "Build and
## drive" hands the drawing to Game.request_circuit(): the compiler builds a world round the
## road by its own rules (tools/mapgen/japan.py --circuit; docs/JAPAN.md, "A circuit of your
## own") and the drive is a free roam of it. The drawing is kept (user://circuits/board.json),
## so the page shows it again after a drive and the next time the game runs.
## Back / Esc returns to the hub (the title screen handles Esc).

signal back_requested

const UITheme := preload("res://scripts/ui/ui_theme.gd")
const UIMotion := preload("res://scripts/ui/ui_motion.gd")
const UIApi := preload("res://scripts/ui/ui_api.gd")
const InkButton := preload("res://scripts/ui/widgets/ink_button.gd")
const Segmented := preload("res://scripts/ui/widgets/segmented.gd")
const DrawingBoard := preload("res://scripts/ui/widgets/drawing_board.gd")
const PaperCard := preload("res://scripts/ui/widgets/paper_card.gd")

const MARGIN := Vector2(96, 64)
const BOARD_SIZE := 600.0
const SAVE_PATH := "user://circuits/board.json"
const RELIEFS: Array[String] = ["plain", "hills", "mountain"]
const SURFACES: Array[String] = ["tarmac", "gravel", "dirt"]
const WIDTHS: Array[float] = [5.5, 7.0, 9.0]
const NOTE := "The map compiler builds a world round your road: it cuts the road into the ground, then adds banks, corner signs, guardrails and the planting, by the same rules as a real place."

var board: DrawingBoard
var relief_picker: Segmented
var surface_picker: Segmented
var width_picker: Segmented
var drive_button: Button
var back_button: Button

var _seed := 1
var _rng := RandomNumberGenerator.new()
var _col := VBoxContainer.new()
var _header := HBoxContainer.new()
var _row := HBoxContainer.new()
var _side := VBoxContainer.new()
var _card: PaperCard
var _status: Label
var _ground_button: Button
var _undo_button: Button
var _clear_button: Button
var _random_button: Button
var _loaded := false


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	_rng.randomize()
	_col.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_LEFT)
	_col.grow_vertical = Control.GROW_DIRECTION_BEGIN
	_col.offset_left = MARGIN.x
	_col.offset_right = MARGIN.x
	_col.offset_top = -MARGIN.y
	_col.offset_bottom = -MARGIN.y
	_col.add_theme_constant_override("separation", 16)
	_col.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_col)

	_header.add_theme_constant_override("separation", 18)
	_header.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_col.add_child(_header)
	var kanji := UITheme.make_label("図", UITheme.FONT_BRUSH, 70, UITheme.VERMILION)
	kanji.label_settings.outline_size = 12
	kanji.label_settings.outline_color = Color(1, 1, 1, 0.5)
	_header.add_child(kanji)
	var hcol := VBoxContainer.new()
	hcol.add_theme_constant_override("separation", 0)
	hcol.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	hcol.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_header.add_child(hcol)
	var over := _label("CIRCUIT · DRAW A ROAD · THE COMPILER BUILDS THE REST", UITheme.tracked(UITheme.FONT_UI_BLACK, 4), 14, 0.62)
	hcol.add_child(over)
	var title := UITheme.make_label("Draw a circuit", UITheme.FONT_TITLE, 44, UITheme.INK)
	title.label_settings.outline_size = 14
	title.label_settings.outline_color = Color(1, 1, 1, 0.45)
	hcol.add_child(title)

	_row.add_theme_constant_override("separation", 34)
	_row.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_col.add_child(_row)
	board = DrawingBoard.new()
	board.custom_minimum_size = Vector2(BOARD_SIZE, BOARD_SIZE)
	board.changed.connect(_on_board_changed)
	_row.add_child(board)

	# the choices sit on paper: the title's scene moves behind this page
	_card = PaperCard.new()
	_card.padding = Vector4(30, 26, 30, 26)
	_card.paper_alpha = 0.9
	_card.size_flags_vertical = Control.SIZE_SHRINK_END
	_row.add_child(_card)
	_side.add_theme_constant_override("separation", 10)
	_side.custom_minimum_size = Vector2(500, 0)
	_side.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_card.add_child(_side)
	var note := UITheme.make_label(NOTE, UITheme.FONT_UI_BOLD, 17, Color(UITheme.INK, 0.74))
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.custom_minimum_size = Vector2(500, 0)
	_side.add_child(note)
	_side.add_child(_gap(4))
	relief_picker = _picker("GROUND", ["Plain", "Hills", "Mountain"], 1)
	surface_picker = _picker("SURFACE", ["Tarmac", "Gravel", "Dirt"], 0)
	width_picker = _picker("WIDTH", ["5.5 m", "7 m", "9 m"], 1)
	_side.add_child(_gap(4))
	var tools := HBoxContainer.new()
	tools.add_theme_constant_override("separation", 8)
	tools.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_side.add_child(tools)
	_random_button = _button(tools, "Random circuit", &"", _on_random)
	_undo_button = _button(tools, "Undo", &"QuietButton", func() -> void: board.undo())
	_clear_button = _button(tools, "Clear", &"QuietButton", func() -> void: board.clear())
	var ground_row := HBoxContainer.new()
	ground_row.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_side.add_child(ground_row)
	_ground_button = _button(ground_row, "", &"QuietButton", _on_new_ground)
	_side.add_child(_gap(6))
	_status = UITheme.make_label("", UITheme.FONT_UI_BOLD, 19, Color(UITheme.INK, 0.9))
	_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_status.custom_minimum_size = Vector2(500, 54)
	_side.add_child(_status)
	var go := HBoxContainer.new()
	go.add_theme_constant_override("separation", 10)
	go.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_side.add_child(go)
	drive_button = _button(go, "Build and drive  ›", &"PrimaryButton", _on_drive)
	drive_button.add_theme_font_size_override("font_size", 24)
	(drive_button as InkButton).press_sound = &"start"
	back_button = _button(go, "‹  Back", &"QuietButton", func() -> void: back_requested.emit())
	(back_button as InkButton).press_sound = &"back"
	visible = false


func _label(text: String, font: Font, font_size: int, alpha: float) -> Label:
	var l := UITheme.make_label(text, font, font_size, Color(UITheme.INK, alpha))
	l.label_settings.outline_size = 9
	l.label_settings.outline_color = Color(1, 1, 1, 0.45)
	return l


func _gap(h: float) -> Control:
	var gap := Control.new()
	gap.custom_minimum_size = Vector2(0, h)
	gap.mouse_filter = Control.MOUSE_FILTER_IGNORE
	return gap


func _picker(caption: String, options: Array, selected: int) -> Segmented:
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 14)
	row.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_side.add_child(row)
	var l := UITheme.make_label(caption, UITheme.tracked(UITheme.FONT_UI_BLACK, 3), 14, Color(UITheme.INK, 0.62))
	l.custom_minimum_size = Vector2(96, 0)
	l.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	row.add_child(l)
	var seg := Segmented.new()
	seg.min_segment_width = 116.0
	seg.height = 46.0
	seg.font_size = 18
	seg.options = PackedStringArray(options)
	seg.selected = selected
	seg.changed.connect(func(_i: int) -> void: _on_option_changed())
	row.add_child(seg)
	return seg


func _button(parent: Control, text: String, variation: StringName, on_pressed: Callable) -> Button:
	var b := InkButton.new()
	b.text = text
	if variation != &"":
		b.theme_type_variation = variation
	b.add_theme_font_size_override("font_size", 20)
	b.pressed.connect(on_pressed)
	parent.add_child(b)
	return b


# ---------------------------------------------------------------- the drawing

## What the compiler is given: the road as drawn (rounded, closed) and the three choices.
func drawing() -> Dictionary:
	var pts: Array = []
	for p in board.line():
		pts.append([snappedf(p.x, 0.01), snappedf(p.y, 0.01)])
	return {"title": "Your circuit", "points": pts, "width": WIDTHS[width_picker.selected],
			"surface": SURFACES[surface_picker.selected], "relief": RELIEFS[relief_picker.selected], "seed": _seed}


func _refresh() -> void:
	_ground_button.text = "New ground  ·  no. %d" % _seed
	var why := board.problem()
	var missing: String = UIApi.game().circuit_compiler_missing()
	if why == "" and missing != "":
		why = missing
	drive_button.disabled = why != ""
	drive_button.focus_mode = Control.FOCUS_NONE if why != "" else Control.FOCUS_ALL
	_undo_button.disabled = board.is_empty()
	_clear_button.disabled = board.is_empty()
	if why != "":
		_status.text = why
	else:
		_status.text = "%.2f km of %s, %s wide, on %s." % [board.length() / 1000.0, SURFACES[surface_picker.selected],
				width_picker.options[width_picker.selected], ["a plain", "hills", "a mountain"][relief_picker.selected]]


func _on_board_changed() -> void:
	_refresh()
	_save()


func _on_option_changed() -> void:
	_refresh()
	_save()


func _on_random() -> void:
	board.random_circuit(_rng)


func _on_new_ground() -> void:
	_seed = _rng.randi_range(1, 9999)
	_refresh()
	_save()


func _on_drive() -> void:
	if not visible or modulate.a < 0.5 or board.problem() != "":
		return
	_save()
	UIApi.game().request_circuit(drawing())


func _save() -> void:
	if not _loaded or not bool(UIApi.game().persistent):
		return
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(SAVE_PATH.get_base_dir()))
	var f := FileAccess.open(SAVE_PATH, FileAccess.WRITE)
	if f != null:
		f.store_string(JSON.stringify({"strokes": board.get_strokes(), "relief": relief_picker.selected,
				"surface": surface_picker.selected, "width": width_picker.selected, "seed": _seed}))


func _load() -> void:
	if _loaded:
		return
	if bool(UIApi.game().persistent) and FileAccess.file_exists(SAVE_PATH):
		var d: Variant = JSON.parse_string(FileAccess.get_file_as_string(SAVE_PATH))
		if d is Dictionary:
			relief_picker.selected = clampi(int(d.get("relief", 1)), 0, RELIEFS.size() - 1)
			surface_picker.selected = clampi(int(d.get("surface", 0)), 0, SURFACES.size() - 1)
			width_picker.selected = clampi(int(d.get("width", 1)), 0, WIDTHS.size() - 1)
			_seed = maxi(int(d.get("seed", 1)), 1)
			if d.get("strokes") is Array:
				board.set_strokes(d["strokes"])
	_loaded = true


# ---------------------------------------------------------------- show / hide

## Slides the page in.
func enter(delay: float = 0.0) -> void:
	visible = true
	modulate.a = 1.0
	_load()
	_refresh()
	UIMotion.layout_now(self)
	var d := delay
	for r: Control in [_header, board, _card]:
		UIMotion.rise_in(r, d, 28.0)
		d += 0.07
	(_random_button if drive_button.disabled else drive_button).grab_focus()


## Back to the hub: the page slides away to the right.
func leave() -> void:
	var tw := UIMotion.tween(self)
	tw.tween_property(self, "modulate:a", 0.0, 0.26)
	tw.tween_callback(func() -> void:
		visible = false
		modulate.a = 1.0)
	var i := 0
	for r: Control in [_header, board, _card]:
		UIMotion.slide_out(r, Vector2(60, 0), 0.02 * i, 0.24)
		i += 1


## A drive starts: the page falls away.
func leave_for_drive() -> void:
	for r: Control in [_header, board, _card]:
		UIMotion.slide_out(r, Vector2(-40, 0))
