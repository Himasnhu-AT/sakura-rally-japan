extends Control
## The drawing board of the title's Circuit page: a square of paper with a grid, EXTENT metres
## across, on which a road is drawn with the mouse. Hold the button and draw; a click adds one
## point; each stroke carries on from the end of the one before. What is built is `line()`:
## the strokes joined in order, closed from the last point to the first and rounded.
## Right click takes the last stroke back.

signal changed

const UITheme := preload("res://scripts/ui/ui_theme.gd")

const EXTENT := 2400.0 ## metres across the board
const GRID := 200.0 ## metres between its lines
const MIN_STEP := 14.0 ## metres between the points kept of a stroke
const LENGTH_MIN := 300.0 ## metres: the compiler's least (tools/mapgen/lib/drawn.py)
const EDGE := 60.0 ## metres kept free at the board's edge

## The strokes, in metres from the board's centre: +x east, +y south (the pack's z).
var strokes: Array[PackedVector2Array] = []

var _down := false
var _line := PackedVector2Array()
var _crossed := false
var _font: Font = UITheme.FONT_UI_BOLD
var _paper := StyleBoxFlat.new()


func _init() -> void:
	_paper.bg_color = Color(UITheme.PAPER, 0.94)
	_paper.set_corner_radius_all(18)
	_paper.corner_detail = 10
	_paper.border_color = Color(UITheme.INK, 0.16)
	_paper.set_border_width_all(2)
	_paper.shadow_color = Color(UITheme.INK, 0.16)
	_paper.shadow_size = 14
	_paper.shadow_offset = Vector2(0, 4)


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_STOP
	mouse_default_cursor_shape = Control.CURSOR_CROSS
	focus_mode = Control.FOCUS_NONE
	resized.connect(queue_redraw)


# ---------------------------------------------------------------- the drawing

## The road as it will be built: closed and rounded (empty until there are three points).
func line() -> PackedVector2Array:
	return _line


## Its length in metres.
func length() -> float:
	var total := 0.0
	for i in _line.size():
		total += _line[i].distance_to(_line[(i + 1) % _line.size()])
	return total


## What keeps the drawing from being built ("" when it can be).
func problem() -> String:
	if _line.size() < 3:
		return "Draw the road: hold the mouse button and draw a loop."
	if _crossed:
		return "The road crosses itself. Take the last stroke back and draw it again."
	if length() < LENGTH_MIN:
		return "Too short: %d m. A circuit is %d m at least." % [int(length()), int(LENGTH_MIN)]
	return ""


func is_empty() -> bool:
	return strokes.is_empty()


func clear() -> void:
	strokes.clear()
	_refresh(true)


## Takes the last stroke back.
func undo() -> void:
	if strokes.is_empty():
		return
	strokes.pop_back()
	_refresh(true)


func set_strokes(list: Array) -> void:
	strokes.clear()
	for s: Variant in list:
		var pts := PackedVector2Array()
		for p: Variant in (s as Array):
			pts.append(Vector2(float(p[0]), float(p[1])))
		if not pts.is_empty():
			strokes.append(pts)
	_refresh(true)


## The strokes as plain arrays (for a file).
func get_strokes() -> Array:
	var out: Array = []
	for s in strokes:
		var pts: Array = []
		for p in s:
			pts.append([snappedf(p.x, 0.1), snappedf(p.y, 0.1)])
		out.append(pts)
	return out


## A circuit made up from `rng`: a loop round the centre whose radius swells and narrows, so it
## never crosses itself.
func random_circuit(rng: RandomNumberGenerator) -> void:
	var radius := rng.randf_range(430.0, 640.0)
	var waves: Array = []
	for k in range(2, 7):
		waves.append([k, rng.randf_range(0.04, 0.3) / sqrt(float(k - 1)), rng.randf_range(0.0, TAU)])
	var stretch := Vector2(rng.randf_range(0.9, 1.5), rng.randf_range(0.75, 1.1))
	var turn := rng.randf_range(0.0, TAU)
	var limit := EXTENT * 0.5 - EDGE
	var pts := PackedVector2Array()
	var n := 72
	for i in n:
		var a := TAU * i / n
		var r := radius
		for w: Array in waves:
			r *= 1.0 + float(w[1]) * sin(float(w[0]) * a + float(w[2]))
		var p := (Vector2(cos(a), sin(a)) * r * stretch).rotated(turn)
		pts.append(p)
	var most := 0.0
	for p in pts:
		most = maxf(most, maxf(absf(p.x), absf(p.y)))
	if most > limit:
		for i in pts.size():
			pts[i] *= limit / most
	strokes = [pts]
	_refresh(true)


func _points() -> PackedVector2Array:
	var out := PackedVector2Array()
	for s in strokes:
		for p in s:
			if out.is_empty() or out[out.size() - 1].distance_to(p) >= MIN_STEP * 0.5:
				out.append(p)
	if out.size() > 2 and out[0].distance_to(out[out.size() - 1]) < MIN_STEP:
		out.remove_at(out.size() - 1) # the loop was closed by hand
	return out


## Corner cutting (Chaikin), on the closed line: each pass replaces a corner by two points a
## quarter of the way along its sides.
static func _rounded(pts: PackedVector2Array, passes: int) -> PackedVector2Array:
	var cur := pts
	for _k in passes:
		if cur.size() > 700:
			break
		var next := PackedVector2Array()
		for i in cur.size():
			var a := cur[i]
			var b := cur[(i + 1) % cur.size()]
			next.append(a.lerp(b, 0.25))
			next.append(a.lerp(b, 0.75))
		cur = next
	return cur


static func _crosses(pts: PackedVector2Array) -> bool:
	# every other point is enough to find a crossing, and four times fewer pairs
	var p := PackedVector2Array()
	var stride := maxi(1, pts.size() / 260)
	for i in range(0, pts.size(), stride):
		p.append(pts[i])
	var n := p.size()
	for i in n:
		var a := p[i]
		var b := p[(i + 1) % n]
		for j in range(i + 2, n):
			if i == 0 and j == n - 1:
				continue # neighbours round the end
			if Geometry2D.segment_intersects_segment(a, b, p[j], p[(j + 1) % n]) != null:
				return true
	return false


func _refresh(check: bool) -> void:
	var pts := _points()
	_line = _rounded(pts, 3) if pts.size() >= 3 else PackedVector2Array()
	if check:
		_crossed = _line.size() >= 4 and _crosses(_line)
	queue_redraw()
	changed.emit()


# ---------------------------------------------------------------- input

func _px_per_m() -> float:
	return minf(size.x, size.y) / EXTENT


func _to_m(p: Vector2) -> Vector2:
	var limit := EXTENT * 0.5 - EDGE
	var m := (p - size * 0.5) / _px_per_m()
	return Vector2(clampf(m.x, -limit, limit), clampf(m.y, -limit, limit))


func _to_px(m: Vector2) -> Vector2:
	return size * 0.5 + m * _px_per_m()


func _gui_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT:
			if mb.pressed:
				_down = true
				strokes.append(PackedVector2Array([_to_m(mb.position)]))
				_refresh(false)
			elif _down:
				_down = false
				_refresh(true)
			accept_event()
		elif mb.button_index == MOUSE_BUTTON_RIGHT and mb.pressed:
			_down = false
			undo()
			accept_event()
	elif event is InputEventMouseMotion and _down and not strokes.is_empty():
		var p := _to_m((event as InputEventMouseMotion).position)
		var s := strokes[strokes.size() - 1]
		if p.distance_to(s[s.size() - 1]) >= MIN_STEP:
			s.append(p)
			strokes[strokes.size() - 1] = s
			_refresh(false)
		accept_event()


# ---------------------------------------------------------------- picture

func _draw() -> void:
	var rect := Rect2(Vector2.ZERO, size)
	draw_style_box(_paper, rect)
	var s := _px_per_m()
	var half := EXTENT * 0.5
	var n := int(EXTENT / GRID)
	for k in range(1, n):
		var m := -half + k * GRID
		var strong := is_zero_approx(fmod(absf(m), 1000.0))
		var col := Color(UITheme.INK, 0.13 if strong else 0.055)
		var a := _to_px(Vector2(m, -half))
		var b := _to_px(Vector2(m, half))
		draw_line(Vector2(a.x, 10), Vector2(b.x, size.y - 10), col, 1.0)
		a = _to_px(Vector2(-half, m))
		draw_line(Vector2(10, a.y), Vector2(size.x - 10, a.y), col, 1.0)
	# the scale, bottom left: one square of the grid
	var bar_a := Vector2(22, size.y - 22)
	var bar_b := bar_a + Vector2(GRID * s, 0)
	draw_line(bar_a, bar_b, Color(UITheme.INK, 0.6), 2.0)
	draw_line(bar_a + Vector2(0, -5), bar_a + Vector2(0, 5), Color(UITheme.INK, 0.6), 2.0)
	draw_line(bar_b + Vector2(0, -5), bar_b + Vector2(0, 5), Color(UITheme.INK, 0.6), 2.0)
	draw_string(_font, bar_b + Vector2(10, 5), "%d m" % int(GRID), HORIZONTAL_ALIGNMENT_LEFT, -1, 15, Color(UITheme.INK, 0.6))
	if strokes.is_empty():
		var lines := ["Hold the mouse button and draw the road.", "Release, and the next stroke carries on from there.",
				"A click adds one point. Right click takes a stroke back."]
		for i in lines.size():
			var w := _font.get_string_size(lines[i], HORIZONTAL_ALIGNMENT_LEFT, -1, 18).x
			draw_string(_font, Vector2((size.x - w) * 0.5, size.y * 0.5 - 22 + i * 28), lines[i], HORIZONTAL_ALIGNMENT_LEFT, -1, 18,
					Color(UITheme.INK, 0.5 if i == 0 else 0.36))
		return
	if _line.size() >= 3:
		var px := PackedVector2Array()
		for p in _line:
			px.append(_to_px(p))
		px.append(px[0])
		var ink := UITheme.VERMILION if _crossed else UITheme.INK
		draw_polyline(px, Color(1, 1, 1, 0.9), 11.0, true)
		draw_polyline(px, ink, 5.0, true)
		# the start, and which way the lap goes
		var dir := (px[1] - px[0]).normalized()
		var side := Vector2(-dir.y, dir.x)
		draw_line(px[0] - side * 13.0, px[0] + side * 13.0, UITheme.VERMILION, 5.0, true)
		var tip := px[0] + dir * 30.0
		draw_colored_polygon(PackedVector2Array([tip, tip - dir * 15.0 + side * 9.0, tip - dir * 15.0 - side * 9.0]), UITheme.VERMILION)
	else:
		for st in strokes:
			for p in st:
				draw_circle(_to_px(p), 4.0, UITheme.INK)
		var pts := _points()
		if pts.size() == 2:
			draw_line(_to_px(pts[0]), _to_px(pts[1]), UITheme.INK, 4.0, true)
