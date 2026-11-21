extends Control
## Japan page of the title hub: the places a free roam on real roads can start at
## (Game.japan_places(), from assets/maps/japan/map.json; docs/JAPAN.md). An entry starts the
## drive with Game.request_place(id). Each says whether its map is built already: a place not
## yet visited is compiled from real data when chosen, which takes a minute or more. Back / Esc
## returns to the hub (the title screen handles Esc).

signal back_requested

const UITheme := preload("res://scripts/ui/ui_theme.gd")
const UIMotion := preload("res://scripts/ui/ui_motion.gd")
const UIApi := preload("res://scripts/ui/ui_api.gd")
const HubItem := preload("res://scripts/ui/widgets/hub_item.gd")
const InkButton := preload("res://scripts/ui/widgets/ink_button.gd")

const MARGIN := Vector2(96, 64)
const COLUMNS := 2
const NOTE_READY := "Free roam on real roads. The map is built round you as you drive."
const NOTE_FIRST := "Not built yet: choosing it makes the map from real data. A minute or more, and it needs the internet."
const NOTE_ROUGH := "Experimental: a city's elevated roads come out wrong and can block the car."
const NOTE_NONE := "No places here: assets/maps/japan/map.json is missing (tools/mapgen/japan.py --init)."

var items: Array[HubItem] = []
var back_button: Button

var _places: Array[Dictionary] = []
var _col := VBoxContainer.new()
var _header := HBoxContainer.new()
var _note: Label
var _grid := GridContainer.new()
var _back_row := HBoxContainer.new()
var _last := 0


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	_col.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_LEFT)
	_col.grow_vertical = Control.GROW_DIRECTION_BEGIN
	_col.offset_left = MARGIN.x
	_col.offset_right = MARGIN.x
	_col.offset_top = -MARGIN.y
	_col.offset_bottom = -MARGIN.y
	_col.add_theme_constant_override("separation", 14)
	_col.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_col)

	_header.add_theme_constant_override("separation", 18)
	_header.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_col.add_child(_header)
	var kanji := UITheme.make_label("道", UITheme.FONT_BRUSH, 70, UITheme.VERMILION)
	kanji.label_settings.outline_size = 12
	kanji.label_settings.outline_color = Color(1, 1, 1, 0.5)
	_header.add_child(kanji)
	var hcol := VBoxContainer.new()
	hcol.add_theme_constant_override("separation", 0)
	hcol.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	hcol.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_header.add_child(hcol)
	var over := UITheme.make_label("JAPAN · REAL ROADS · FREE ROAM", UITheme.tracked(UITheme.FONT_UI_BLACK, 4), 14, Color(UITheme.INK, 0.62))
	over.label_settings.outline_size = 8
	over.label_settings.outline_color = Color(1, 1, 1, 0.4)
	hcol.add_child(over)
	var title := UITheme.make_label("Choose a place", UITheme.FONT_TITLE, 44, UITheme.INK)
	title.label_settings.outline_size = 14
	title.label_settings.outline_color = Color(1, 1, 1, 0.45)
	hcol.add_child(title)

	_note = UITheme.make_label(NOTE_READY, UITheme.FONT_UI_BOLD, 18, Color(UITheme.INK, 0.78))
	_note.label_settings.outline_size = 10
	_note.label_settings.outline_color = Color(1, 1, 1, 0.45)
	_col.add_child(_note)

	_grid.columns = COLUMNS
	_grid.add_theme_constant_override("h_separation", 34)
	_grid.add_theme_constant_override("v_separation", 0)
	_grid.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_col.add_child(_grid)

	_back_row.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_col.add_child(_back_row)
	back_button = InkButton.new()
	back_button.text = "‹  Back"
	back_button.theme_type_variation = &"QuietButton"
	back_button.add_theme_font_size_override("font_size", 20)
	back_button.press_sound = &"back"
	back_button.pressed.connect(func() -> void: back_requested.emit())
	_back_row.add_child(back_button)
	visible = false


## The entries, made anew each time the page opens: a place driven since then is built now.
func _fill() -> void:
	for c in _grid.get_children():
		_grid.remove_child(c)
		c.queue_free()
	items.clear()
	_places = UIApi.game().japan_places()
	for p: Dictionary in _places:
		var item := HubItem.new()
		item.setup(HubItem.Kind.NORMAL, str(p["jp"]).substr(0, 1), _status(p), str(p["title"]))
		item.press_sound = &"start"
		item.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
		item.pressed.connect(_on_pressed.bind(items.size()))
		item.focus_entered.connect(_on_focused.bind(items.size()))
		_grid.add_child(item)
		items.append(item)
	_note.text = NOTE_NONE if items.is_empty() else NOTE_READY
	_link_focus()


func _status(p: Dictionary) -> String:
	var built := "READY" if bool(p["ready"]) else "BUILT ON FIRST VISIT"
	return "%s · %s%s" % [str(p["jp"]), "EXPERIMENTAL · " if bool(p["rough"]) else "", built]


func _link_focus() -> void:
	var n := items.size()
	for i in n:
		var c := items[i]
		c.focus_neighbor_left = (items[i - 1] if i % COLUMNS > 0 else c).get_path()
		c.focus_neighbor_right = (items[i + 1] if i % COLUMNS < COLUMNS - 1 and i + 1 < n else c).get_path()
		c.focus_neighbor_top = (items[i - COLUMNS] if i >= COLUMNS else c).get_path()
		c.focus_neighbor_bottom = (items[i + COLUMNS] if i + COLUMNS < n else back_button).get_path()
	back_button.focus_neighbor_top = (items[clampi(_last, 0, n - 1)] if n > 0 else back_button).get_path()
	back_button.focus_neighbor_bottom = back_button.get_path()


# ---------------------------------------------------------------- show / hide

## Slides the page in and focuses the place chosen last (or the first).
func enter(delay: float = 0.0) -> void:
	visible = true
	modulate.a = 1.0
	_grid.modulate.a = 1.0 # the last exit faded the grid itself; the entrance fades its entries
	_fill()
	# Undo the last exit's slide offsets before the entrance reads the laid-out positions.
	UIMotion.layout_now(self)
	var d := delay
	for r: Control in [_header, _note]:
		UIMotion.rise_in(r, d, 26.0)
		d += 0.07
	for item in items:
		UIMotion.rise_in(item, d, 30.0, 0.55)
		d += 0.04
	UIMotion.rise_in(_back_row, d, 20.0)
	if items.is_empty():
		back_button.grab_focus()
	else:
		_last = clampi(_last, 0, items.size() - 1)
		items[_last].grab_focus()


## Back to the hub: the page slides away to the right.
func leave() -> void:
	var tw := UIMotion.tween(self)
	tw.tween_property(self, "modulate:a", 0.0, 0.26)
	tw.tween_callback(func() -> void:
		visible = false
		modulate.a = 1.0)
	var i := 0
	for r: Control in [_header, _note, _grid, _back_row]:
		UIMotion.slide_out(r, Vector2(60, 0), 0.02 * i, 0.24)
		i += 1


## A drive starts: the page falls away.
func leave_for_drive() -> void:
	for r: Control in [_header, _note, _grid, _back_row]:
		UIMotion.slide_out(r, Vector2(-40, 0))


# ---------------------------------------------------------------- events

func _on_focused(i: int) -> void:
	if i >= _places.size():
		return
	_last = i
	var p := _places[i]
	_note.text = NOTE_ROUGH if bool(p["rough"]) else (NOTE_READY if bool(p["ready"]) else NOTE_FIRST)
	back_button.focus_neighbor_top = items[i].get_path()


func _on_pressed(i: int) -> void:
	if not visible or modulate.a < 0.5 or i >= _places.size():
		return
	_last = i
	UIApi.game().request_place(str(_places[i]["id"]))
