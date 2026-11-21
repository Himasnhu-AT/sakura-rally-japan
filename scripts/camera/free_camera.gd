class_name FreeCamera
extends Camera3D
## F in free roam: the camera leaves the car and flies (Main._toggle_free_camera). The car
## stays where it is, out of the simulation, until F brings the view back to it.
##
##   W A S D        forward, left, back, right, along the view
##   Q / E          down / up
##   mouse, arrows  look round
##   Shift          FAST times quicker (hold)
##   wheel          the cruising speed, up and down
##
## The map streams round whichever camera is current (CellStreamer._focus), so the cells, and
## in Japan the sheets, arrive round this one as it travels. It moves on real time: slow
## motion and a held game do not slow it.

const SPEED := 25.0     # m/s
const FAST := 10.0      # with Shift
const SPEED_MIN := 4.0
const SPEED_MAX := 200.0
const LOOK := 0.0025    # rad per pixel of mouse
const TURN := 1.6       # rad/s with the arrow keys

var active := false
var speed := SPEED

var _yaw := 0.0
var _pitch := 0.0
var _last_us := 0


func _ready() -> void:
	physics_interpolation_mode = Node.PHYSICS_INTERPOLATION_MODE_OFF # moved every drawn frame


## Takes over from camera `from`, where it stands.
func start(from: Camera3D) -> void:
	if from != null:
		global_transform = from.global_transform
		fov = from.fov
		near = from.near
	var e := global_basis.get_euler(EULER_ORDER_YXZ)
	_yaw = e.y
	_pitch = e.x
	active = true
	_last_us = Time.get_ticks_usec()
	make_current()
	Input.mouse_mode = Input.MOUSE_MODE_CAPTURED


func stop() -> void:
	if not active:
		return
	active = false
	Input.mouse_mode = Input.MOUSE_MODE_VISIBLE


## The scene's origin moved (MapWorld.shift_origin).
func shift(delta: Vector3) -> void:
	if active:
		global_position -= delta


func _unhandled_input(event: InputEvent) -> void:
	if not active:
		return
	var motion := event as InputEventMouseMotion
	if motion != null and Input.mouse_mode == Input.MOUSE_MODE_CAPTURED:
		_yaw -= motion.relative.x * LOOK
		_pitch = clampf(_pitch - motion.relative.y * LOOK, -1.5, 1.5)
	var button := event as InputEventMouseButton
	if button != null and button.pressed:
		if button.button_index == MOUSE_BUTTON_WHEEL_UP:
			speed = minf(speed * 1.25, SPEED_MAX)
		elif button.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			speed = maxf(speed / 1.25, SPEED_MIN)


func _process(_delta: float) -> void:
	if not active:
		return
	var now := Time.get_ticks_usec()
	var dt := minf((now - _last_us) / 1e6, 0.1)
	_last_us = now
	_yaw += (float(Input.is_physical_key_pressed(KEY_LEFT)) - float(Input.is_physical_key_pressed(KEY_RIGHT))) * TURN * dt
	_pitch = clampf(_pitch + (float(Input.is_physical_key_pressed(KEY_UP)) - float(Input.is_physical_key_pressed(KEY_DOWN))) * TURN * dt, -1.5, 1.5)
	global_basis = Basis.from_euler(Vector3(_pitch, _yaw, 0.0), EULER_ORDER_YXZ)
	var move := Vector3(
			float(Input.is_physical_key_pressed(KEY_D)) - float(Input.is_physical_key_pressed(KEY_A)),
			float(Input.is_physical_key_pressed(KEY_E)) - float(Input.is_physical_key_pressed(KEY_Q)),
			float(Input.is_physical_key_pressed(KEY_S)) - float(Input.is_physical_key_pressed(KEY_W)))
	if move == Vector3.ZERO:
		return
	var v := speed * (FAST if Input.is_physical_key_pressed(KEY_SHIFT) else 1.0)
	# along the view, and straight up and down whatever the pitch
	global_position += (global_basis * Vector3(move.x, 0.0, move.z)).normalized() * v * dt if Vector2(move.x, move.z) != Vector2.ZERO else Vector3.ZERO
	global_position += Vector3.UP * move.y * v * dt
