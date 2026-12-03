#!/usr/bin/env python3
"""
Counter-Lan - Counter-Clone 2 base, LAN multiplayer (no internet) (wave-based, against bots).

Setup:    pip install ursina      Run:  python3 counter_clone.py

WASD move · Space jump · Shift silent walk · Ctrl crouch
Left click fire / karambit slash · Right click: aim (AWP 2-level scope), karambit stab
B shop (starting money available; rifle, AWP, armor, health)
Scroll wheel or 1 rifle · 2 pistol · 3 karambit · 4 AWP · 5 SMG · 6 shotgun · 7 Deagle (after purchase)
R reload · E cycle skin · F weapon inspect (animation) · Esc main menu
Sounds are auto-generated into the cc_sounds folder on first run.

New: tactical radar top-right (thinking/spotting bots orange, others red) ·
kill streak bonus credits and on-screen messages · "Nightmare" difficulty tier ·
streak and Deagle missions.
"""
import os, random, math, heapq, struct, wave, tempfile
import json, socket, threading, queue, time as pytime
from pathlib import Path
from ursina import *
from ursina.prefabs.first_person_controller import FirstPersonController

TEST = bool(os.environ.get('CC_TEST'))
app = Ursina(title='Counter-Lan', borderless=False,
             window_type='offscreen' if TEST else 'onscreen')
window.exit_button.visible = False
# Low-end / GPU-less laptop settings: resolution lowered, draw distance limited, effects reduced.
LOW_END = not TEST and os.environ.get('CC_HIGH') is None
MAX_BOTS = 6 if LOW_END else 30          # upper limit per wave (AI and draw load)
DECAL_MAX = 20 if LOW_END else 60        # maximum bullet decals on walls
BLOOD_N = 3 if LOW_END else 6            # number of blood particles
window.fps_counter.enabled = not LOW_END
if LOW_END:
    window.size = (1280, 720)
    camera.clip_plane_far = 80           # far geometry not drawn
camera.fov = 95
if TEST:  # no mouse lock in offscreen test
    type(mouse).locked = property(lambda self: False, lambda self, v: None)
    type(mouse).visible = property(lambda self: False, lambda self, v: None)

# ================================================================ SOUNDS (procedural)
SR = 22050


def _noise(n): return [random.uniform(-1, 1) for _ in range(n)]


def _lp(data, a):
    y, out = 0.0, []
    for x in data:
        y += a * (x - y); out.append(y)
    return out


def gen_gun(dur, f, crack, rumble, post=1.0):
    # realistic gun sound: punchy body (low freq) + short crack + long muffled tail
    n = int(SR * dur); hi = _lp(_noise(n), .35); lo = _lp(_noise(n), rumble); out = []
    for i in range(n):
        t = i / SR
        out.append(.8 * math.sin(6.283 * f * t) * math.exp(-t * 16)
                   + .7 * hi[i] * math.exp(-t * crack) + 2.5 * lo[i] * math.exp(-t * 3.5))
    if post < 1:  # muffled sound from a distance
        out = _lp([math.tanh(x * 1.5) for x in out], post)
    return out


def gen_swing():
    n = int(SR * .3); out = []; y = 0.0
    for i in range(n):
        t = i / n; y += (.08 + .5 * t) * (random.uniform(-1, 1) - y)
        out.append(y * 3.0 * math.sin(math.pi * t) ** 2)
    return out


def gen_hit():
    return [(random.uniform(-1, 1) * .6 + math.sin(6.283 * 260 * i / SR)) * math.exp(-i / SR * 45) * .7
            for i in range(int(SR * .15))]


def gen_step():  # soft 'thud' footstep sound
    n = int(SR * .14); ns = _lp(_noise(n), .05)
    return [(ns[i] * 4 + math.sin(6.283 * 80 * i / SR)) * math.exp(-i / SR * 28) for i in range(n)]


def gen_reload():
    n = int(SR * .9); out = [0.0] * n
    for off, amp in ((.05, .8), (.5, .9), (.72, .6)):
        for i in range(int(SR * .03)):
            idx = int(off * SR) + i
            if idx < n: out[idx] += amp * random.uniform(-1, 1) * math.exp(-i / SR * 200)
    return out


def gen_tick(f=1000, d=.05):
    return [math.sin(6.283 * f * i / SR) * math.exp(-i / SR * 70) * .25 for i in range(int(SR * d))]


def gen_tink():  # metallic ring during knife spin
    n = int(SR * .35)
    return [(math.sin(6.283 * 2900 * i / SR) * .6 + math.sin(6.283 * 4300 * i / SR) * .4) * math.exp(-i / SR * 22) for i in range(n)]


def gen_hurt():
    n = int(SR * .25); ns = _lp(_noise(n), .1)
    return [(math.sin(6.283 * 110 * i / SR) * .8 + ns[i] * 3) * math.exp(-i / SR * 12) for i in range(n)]


SPECS = {
    'awp': lambda: gen_gun(1.0, 90, 60, .008), 'rifle': lambda: gen_gun(.6, 130, 90, .012), 'pistol': lambda: gen_gun(.35, 170, 130, .02),
    'bot_shot': lambda: gen_gun(.6, 110, 50, .008, post=.25), 'swing': gen_swing, 'knife_hit': gen_hit,
    'step': gen_step, 'reload': gen_reload, 'tick': gen_tick, 'hurt': gen_hurt,
    'draw': lambda: gen_tick(700, .08), 'tink': gen_tink,
    'smg': lambda: gen_gun(.45, 230, 110, .015), 'shotgun': lambda: gen_gun(.9, 75, 40, .006),
    'deagle': lambda: gen_gun(.6, 110, 60, .01),
}
def norm(d):  # prevent clipping: scale peak to .85
    pk = max(1e-6, max(abs(x) for x in d)); return [x * .85 / pk for x in d]


snd_dir = Path(__file__).resolve().parent / 'cc_sounds'
try:
    snd_dir.mkdir(exist_ok=True)
except OSError:
    snd_dir = Path(tempfile.gettempdir()) / 'cc_sounds'; snd_dir.mkdir(exist_ok=True)
SFX = {}
for name, fn in SPECS.items():
    path = snd_dir / f'{name}_v5.wav'  # v5: new sound generation (old v4 files not used)
    if not path.exists():
        with wave.open(str(path), 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes(b''.join(struct.pack('<h', int(max(-1, min(1, x)) * 30000)) for x in norm(fn())))
    SFX[name] = [app.loader.loadSfx(str(path)) for _ in range(3)]
    SFX[name].append(0)  # last element: round-robin counter


# User's own sound files (in cc_sounds folder). Falls back to generated sounds if not found.
CUSTOM_SFX = {'step': 'valorant-footstep.mp3', 'reload': 'y2mate_Yhp3vNo.mp3'}
VOL_MUL = {'step': 1.6, 'reload': .45, 'swing': .45}   # footstep volume slightly raised, reload volume lowered
for name, fname in CUSTOM_SFX.items():
    f = snd_dir / fname
    if f.exists():
        try:
            SFX[name] = [app.loader.loadSfx(str(f)) for _ in range(3)]; SFX[name].append(0)
        except Exception as e:
            print('failed to load sound:', fname, e)


def play(name, vol=1.0):
    vol *= VOL_MUL.get(name, 1.0)
    if vol <= 0.02: return
    pool = SFX[name]; i = pool[-1]; pool[-1] = (i + 1) % (len(pool) - 1)
    s = pool[i]; s.setVolume(min(1.0, vol)); s.setPlayRate(random.uniform(.94, 1.06)); s.play()


# ================================================================ MAP
random.seed(1337)  # same map on all machines (required for LAN)
HALF, CELL = 80, 2
N = HALF * 2 // CELL
boxes = []
Sky()
Entity(model='plane', scale=HALF * 2 + 10, color=color.hex('#b59f70'), texture='white_cube',
       texture_scale=(HALF, HALF), collider='box')
BCOLS = [color.hex(c) for c in ('#8a7a5c', '#7d8a6e', '#8c6f5a', '#6f7d8c', '#9a8f78')]
CRATE = color.hex('#6b4f2a')


STATIC_GROUPS = {}   # boxes with same texture are grouped under one parent and combined into a single mesh


def _static_group(tex, x, z):  # 20 m chunks: raycasts only check nearby triangles
    key = (tex, int((x + HALF) // 20), int((z + HALF) // 20))
    if key not in STATIC_GROUPS: STATIC_GROUPS[key] = Entity(texture=tex)
    return STATIC_GROUPS[key]


def block(x, z, w, d, h=5, col=None, tex='brick'):
    e = Entity(parent=_static_group(tex, x, z), model='cube', position=(x, h / 2, z), scale=(w, h, d),
               color=col or BCOLS[0], texture=tex, texture_scale=(max(w, d) / 3, h / 3))  # required for texture scaling
    boxes.append((x - w / 2, x + w / 2, z - d / 2, z + d / 2))
    return e


def wall_x(cx, z, length, off, gw, h=5, col=None):
    if gw <= 0: block(cx, z, length, 1, h, col); return
    l, r = cx - length / 2, cx + length / 2; gs = cx + off - gw / 2; ge = gs + gw
    block((l + gs) / 2, z, gs - l, 1, h, col); block((ge + r) / 2, z, r - ge, 1, h, col)


def wall_z(x, cz, length, off, gw, h=5, col=None):
    if gw <= 0: block(x, cz, 1, length, h, col); return
    l, r = cz - length / 2, cz + length / 2; gs = cz + off - gw / 2; ge = gs + gw
    block(x, (l + gs) / 2, 1, gs - l, h, col); block(x, (ge + r) / 2, 1, r - ge, h, col)


def building(cx, cz, s=16):
    col = random.choice(BCOLS); doors = random.sample(range(4), random.choice([2, 3]))
    for side in range(4):
        gw = 5 if side in doors else 0; off = random.uniform(-s / 2 + 3.5, s / 2 - 3.5)
        if side == 0: wall_x(cx, cz + s / 2, s, off, gw, col=col)
        elif side == 1: wall_x(cx, cz - s / 2, s, off, gw, col=col)
        elif side == 2: wall_z(cx + s / 2, cz, s, off, gw, col=col)
        else: wall_z(cx - s / 2, cz, s, off, gw, col=col)
    if random.random() < .6:
        wall_x(cx, cz + random.uniform(-3, 3), s * .5, 0, 0, h=3.5, col=col)
    block(cx + random.uniform(-4, 4), cz + random.uniform(-5, 5), 2, 2, h=2, col=CRATE, tex='white_cube')


for sx, sz, w, d in ((0, HALF, HALF * 2, 1), (0, -HALF, HALF * 2, 1), (HALF, 0, 1, HALF * 2), (-HALF, 0, 1, HALF * 2)):
    block(sx, sz, w, d, h=8, col=color.hex('#6a5f4a'))
for gx in (-52, -26, 0, 26, 52):
    for gz in (-40, -14, 14, 40, 64):
        if random.random() < .82: building(gx, gz)
        else: block(gx, gz, 3, 3, h=2.2, col=CRATE, tex='white_cube')
for _ in range(90):  # street cover objects
    x, z = random.uniform(-74, 74), random.uniform(-62, 74)
    w, d, h = random.choice([(2.5, 2.5, 2.4), (8, 1, 1.6), (1, 8, 1.6), (3, 3, 3)])
    if any(x - w / 2 - 2.5 < b[1] and x + w / 2 + 2.5 > b[0] and z - d / 2 - 2.5 < b[3] and z + d / 2 + 2.5 > b[2] for b in boxes):
        continue
    block(x, z, w, d, h=h, col=CRATE, tex='white_cube')
for _g in STATIC_GROUPS.values():   # one mesh per texture + mesh collider (raycasts work too)
    _g.combine(); _g.collider = 'mesh'

# ================================================================ PATHFINDING (A*)
blocked = [[False] * N for _ in range(N)]


def w2c(x, z): return (min(N - 1, max(0, int((x + HALF) // CELL))), min(N - 1, max(0, int((z + HALF) // CELL))))
def c2w(i, j): return Vec3(i * CELL - HALF + CELL / 2, 0, j * CELL - HALF + CELL / 2)


for (x0, x1, z0, z1) in boxes:
    i0, j0 = w2c(x0 - 1.2, z0 - 1.2); i1, j1 = w2c(x1 + 1.2, z1 + 1.2)
    for i in range(i0, i1 + 1):
        for j in range(j0, j1 + 1):
            c = c2w(i, j)
            if x0 - 1.0 < c.x < x1 + 1.0 and z0 - 1.0 < c.z < z1 + 1.0: blocked[i][j] = True

DIRS = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]


def nearest_free(c):
    if not blocked[c[0]][c[1]]: return c
    for r in range(1, 5):
        for dx in range(-r, r + 1):
            for dz in range(-r, r + 1):
                i, j = c[0] + dx, c[1] + dz
                if 0 <= i < N and 0 <= j < N and not blocked[i][j]: return (i, j)
    return None


def astar(s, g):
    g = nearest_free(g); s = nearest_free(s)
    if not g or not s: return None
    NN = N * N; start = s[0] * N + s[1]; goal = g[0] * N + g[1]
    if start == goal: return []
    gc = [1e9] * NN; came = [-1] * NN; gc[start] = 0.0   # flat lists: much faster than dicts
    openh = [(0.0, start)]; it = 0
    while openh and it < 6000:
        it += 1; _, c = heapq.heappop(openh)
        if c == goal: break
        ci, cj = divmod(c, N); base = gc[c]
        for dx, dz in DIRS:
            ni, nj = ci + dx, cj + dz
            if not (0 <= ni < N and 0 <= nj < N) or blocked[ni][nj]: continue
            diag = dx and dz
            if diag and (blocked[ci + dx][cj] or blocked[ci][cj + dz]): continue
            nc = base + (1.414 if diag else 1.0); n = ni * N + nj
            if nc < gc[n]:
                gc[n] = nc; came[n] = c
                heapq.heappush(openh, (nc + math.hypot(g[0] - ni, g[1] - nj), n))
    if came[goal] == -1: return None
    path, c = [], goal
    while c != start:
        path.append(c2w(c // N, c % N)); c = came[c]
    return path[::-1]


def random_node():
    for _ in range(80):
        i, j = random.randrange(N), random.randrange(N)
        if not blocked[i][j]: return (i, j)
    return (N // 2, 2)


def free(p): i, j = w2c(p.x, p.z); return not blocked[i][j]


# ================================================================ PLAYER
# ================================================================ CS-STYLE MOVEMENT (Source/CS2 physics)
# Units: metres and seconds. Coefficients calibrated to CS2 sv_accelerate / sv_friction / sv_airaccelerate / gravity
# ratios, scaled to preserve the game's run speed (7 m/s).
CS_ACCEL = 5.5        # ground acceleration (stop -> direction-change feel comes from here)
CS_FRICTION = 5.2     # ground friction: controlled deceleration on release, counter-strafing effective
CS_STOP = 1.9         # friction constant below this speed (quick stop without sliding)
CS_AIR_ACCEL = 12.0   # air acceleration
CS_AIR_CAP = .6       # effective speed cap for air direction change (~30 units): limited air control
CS_GRAV = 15.2        # gravity (800 units/s²)
CS_JUMP_V = 5.9       # jump initial velocity
CS_MAX_H = 9.5        # horizontal speed cap that cannot be exceeded even with bunny hop
CS_RADIUS = .35       # player radius (wall collision)


class CSPlayer(FirstPersonController):
    """Preserves FirstPersonController's look/camera structure; rewrites movement with Source-style physics."""
    def __init__(self, **kw):
        super().__init__(**kw)
        self.cv = Vec3(0, 0, 0)       # velocity vector (y included)
        self.jump_req = False          # jump key: valid only on the frame pressed and when grounded

    def input(self, key):
        if key == 'space': self.jump_req = True

    def hspeed(self): return (self.cv.x ** 2 + self.cv.z ** 2) ** .5

    def _accel(self, wd, cap, full, rate, dt):   # Source PM_Accelerate
        add = cap - (self.cv.x * wd.x + self.cv.z * wd.z)
        if add > 0:
            a = min(rate * full * dt, add); self.cv.x += wd.x * a; self.cv.z += wd.z * a

    def _friction(self, dt):                      # Source PM_Friction
        s = self.hspeed()
        if s > 0:
            n = max(0.0, s - max(s, CS_STOP) * CS_FRICTION * dt) / s
            self.cv.x *= n; self.cv.z *= n

    def _move_h(self, dx, dz):                    # horizontal movement: slide along walls on collision
        for h in (.3, 1.2):
            m = Vec3(dx, 0, dz); d = m.length()
            if d < 1e-6: break
            r = raycast(self.world_position + Vec3(0, h, 0), m / d, distance=d + CS_RADIUS, ignore=self.ignore_list)
            if r.hit:
                n = Vec3(r.world_normal.x, 0, r.world_normal.z)
                if n.length() > .01:
                    n = n.normalized(); k = m.dot(n)
                    if k < 0: m = m - n * k
                    into = self.cv.x * n.x + self.cv.z * n.z
                    if into < 0: self.cv.x -= n.x * into; self.cv.z -= n.z * into
                    dx, dz = m.x, m.z
        return dx, dz

    def update(self):
        dt = min(time.dt, 1 / 30)
        self.rotation_y += mouse.velocity[0] * self.mouse_sensitivity[1]          # mouse look (same as FPC)
        self.camera_pivot.rotation_x -= mouse.velocity[1] * self.mouse_sensitivity[0]
        self.camera_pivot.rotation_x = clamp(self.camera_pivot.rotation_x, -90, 90)

        wish = self.forward * (held_keys['w'] - held_keys['s']) + self.right * (held_keys['d'] - held_keys['a'])
        wish.y = 0; has = wish.length() > .01
        wd = wish.normalized() if has else Vec3(0, 0, 0)
        full = max(0.0, self.speed)                                           # current max walk/run speed
        jump = self.jump_req; self.jump_req = False

        if self.grounded and jump and full > 0:                               # jump: before friction -> speed is preserved
            self.cv.y = CS_JUMP_V; self.grounded = False
        if self.grounded:
            self._friction(dt); self.cv.y = 0
            if has: self._accel(wd, full, full, CS_ACCEL, dt)
        else:
            self.cv.y -= CS_GRAV * dt
            if has: self._accel(wd, min(full, CS_AIR_CAP), full, CS_AIR_ACCEL, dt)

        h = self.hspeed()
        if h > CS_MAX_H: self.cv.x *= CS_MAX_H / h; self.cv.z *= CS_MAX_H / h

        dx, dz = self._move_h(self.cv.x * dt, self.cv.z * dt)
        self.x += dx; self.z += dz; self.y += self.cv.y * dt

        ray = raycast(self.world_position + Vec3(0, .5, 0), Vec3(0, -1, 0), distance=.75, ignore=self.ignore_list)
        if ray.hit and self.cv.y <= 0 and abs(ray.world_point.y - self.y) <= .25:
            self.y = ray.world_point.y; self.cv.y = 0
            if not self.grounded: self.land()
            self.grounded = True
        else:
            self.grounded = False


player = CSPlayer(position=(0, 2, -72), speed=7)
state = dict(hp=100, wave=1, dead=False, kills=0, reloading=False, cool=0.0, kick=0.0, side=1,
             step_t=0.0, recoil=0.0, scoped=0, money=5000, armor=0.0, shop=False, quiet=False, crouch=False, t=0.0,
             streak=0, best_streak=0)
bots = []
decals = []


def make_noise(pos, radius):
    for b in bots:
        if getattr(b, 'net', False): continue
        if not b.dead and b.state in ('patrol', 'search') and (b.position - pos).length() < radius:
            b.hear(pos)


# ================================================================ WEAPONS (viewmodel)
DARK, GLOVE, SLEEVE, CUFF = color.hex('#1c1c1f'), color.hex('#4a4a54'), color.hex('#4d5d3e'), color.hex('#202226')
vm = Entity(parent=camera)


def mk(parent, pos, sc, col, rot=(0, 0, 0)):
    return Entity(parent=parent, model='cube', position=pos, scale=sc, color=col, rotation=rot)


def arm(parent, wrist, elbow, w=.1):  # forearm from wrist to elbow, correctly oriented + cuff
    wr, el = Vec3(*wrist), Vec3(*elbow); d = wr - el; L = d.length(); n = d.normalized()
    rot = (-math.degrees(math.asin(d.y / L)), math.degrees(math.atan2(d.x, d.z)), 0)
    mk(parent, (wr + el) / 2 - n * .02, (w, w * .92, L - .02), SLEEVE, rot)
    mk(parent, wr - n * .045, (w + .02, w * .92 + .015, .08), CUFF, rot)


def hand(parent, pos, thumb=1, sc=1.0):  # palm + four fingers + thumb (fingers pointing forward)
    x, y, z = pos
    mk(parent, (x, y, z), (.095 * sc, .075 * sc, .09 * sc), GLOVE)                       # palm
    for fx in (-.03, -.01, .01, .03):                                                    # fingers
        mk(parent, (x + fx * sc, y - .005 * sc, z + .085 * sc), (.02 * sc, .045 * sc, .075 * sc), GLOVE)
    mk(parent, (x - .055 * thumb * sc, y + .005 * sc, z + .03 * sc), (.03 * sc, .035 * sc, .07 * sc), GLOVE, (0, 25 * thumb, 0))  # thumb


def build_rifle():
    r = Entity(parent=vm); sk = []
    sk += [mk(r, (0, 0, .1), (.07, .1, .5), DARK), mk(r, (0, -.005, .42), (.065, .06, .28), DARK),
           mk(r, (0, -.03, -.25), (.06, .11, .28), DARK, (-8, 0, 0))]
    mk(r, (0, .015, .55), (.025, .025, .4), DARK); mk(r, (0, -.14, .12), (.045, .2, .08), DARK, (18, 0, 0))
    mk(r, (0, .07, 0), (.02, .04, .04), DARK); mk(r, (0, .05, .72), (.01, .05, .01), DARK)
    mk(r, (0, -.13, .3), (.05, .15, .07), DARK, (-10, 0, 0))            # magazine
    mk(r, (0, -.085, .15), (.02, .05, .1), DARK)                          # trigger guard
    mk(r, (0, .075, .25), (.03, .02, .12), GLOVE)                         # charging handle
    mk(r, (0, .015, .8), (.04, .04, .06), DARK)                           # muzzle brake
    mk(r, (0, -.02, -.02), (.075, .02, .3), GLOVE)                        # upper receiver rail
    hand(r, (.03, -.1, -.08)); hand(r, (0, -.08, .45), -1)
    arm(r, (.03, -.11, -.15), (.26, -.36, -.78)); arm(r, (0, -.1, .4), (-.3, -.38, -.05))
    f = mk(r, (0, .02, .8), (.1, .1, .01), color.yellow); f.enabled = False
    return r, sk, f


def build_pistol():
    r = Entity(parent=vm); sk = []
    sk += [mk(r, (0, .02, .1), (.07, .08, .3), DARK)]
    mk(r, (0, -.03, .08), (.065, .06, .26), DARK); mk(r, (0, -.11, -.02), (.06, .16, .08), DARK, (-12, 0, 0))
    mk(r, (0, -.2, -.03), (.05, .12, .07), DARK, (-12, 0, 0))             # magazine (kabzada)
    mk(r, (0, -.09, .07), (.02, .04, .07), DARK)                          # trigger guard
    mk(r, (0, .07, .36), (.02, .03, .02), DARK)                           # front sight
    mk(r, (.045, -.12, -.02), (.01, .12, .06), GLOVE)                     # grip panel
    hand(r, (0, -.1, 0)); hand(r, (-.04, -.12, .1), -1, .9)
    arm(r, (0, -.1, -.07), (.22, -.36, -.72)); arm(r, (-.04, -.13, .04), (-.3, -.4, -.4))
    f = mk(r, (0, .03, .33), (.08, .08, .01), color.yellow); f.enabled = False
    return r, sk, f


def build_awp():
    r = Entity(parent=vm); sk = []
    sk += [mk(r, (0, 0, .05), (.07, .1, .55), DARK), mk(r, (0, -.03, -.35), (.07, .12, .4), DARK, (-6, 0, 0))]
    sk.append(mk(r, (0, -.005, .47), (.07, .08, .34), DARK)); mk(r, (0, .015, .8), (.028, .028, .75), DARK); mk(r, (0, .015, 1.18), (.045, .045, .09), DARK)
    mk(r, (0, .09, .1), (.045, .045, .38), DARK); mk(r, (0, .09, .32), (.065, .065, .06), DARK); mk(r, (0, .09, -.1), (.065, .065, .06), DARK)
    mk(r, (.06, .03, -.02), (.02, .02, .1), DARK, (0, 0, 20)); mk(r, (0, -.1, .0), (.045, .13, .1), DARK)
    mk(r, (0, -.2, .5), (.06, .1, .12), DARK, (-6, 0, 0))                 # magazine
    mk(r, (0, .05, -.2), (.08, .03, .2), GLOVE)                           # cheek rest
    mk(r, (0, .015, 1.05), (.055, .055, .08), DARK)                       # suppressor body
    hand(r, (.03, -.1, -.1)); hand(r, (0, -.08, .5), -1)
    arm(r, (.03, -.11, -.17), (.26, -.36, -.8)); arm(r, (0, -.1, .43), (-.3, -.38, 0))
    f = mk(r, (0, .02, 1.3), (.15, .15, .01), color.yellow); f.enabled = False
    return r, sk, f


KN = None
KNIFE_RUN = 1.25  # run speed multiplier while holding knife
KN_TILT = 0      # blade tip tilt angle (0 = level, negative = points down)


def build_knife():  # Valorant-style karambit: finger through ring, curved blade
    global KN
    k = Entity(parent=vm); KN = Entity(parent=k); sk = []; R = .2; O = Vec3(0, 0, .075); RING = color.hex('#aab0b8')
    for i in range(10):  # ring (hollow) - rotation pivot at origin
        a = math.radians(i * 36)
        mk(KN, (0, .04 * math.sin(a), .04 * math.cos(a)), (.022, .016, .02), RING, (math.degrees(a) + 90, 0, 0))
    mk(KN, (0, 0, .05), (.03, .03, .05), DARK)                                   # ring-to-handle bridge
    for th in range(0, 100, 5):
        a = math.radians(th + 2.5); u = Vec3(0, math.cos(a), math.sin(a)); C = Vec3(0, -R, 0) + O
        L = R * math.radians(5) * 1.2
        if th < 45:                                                               # handle
            mk(KN, C + u * (R - .02), (.03, .04, L), DARK, (th + 2.5, 0, 0))
            sk.append(mk(KN, C + u * (R + .002), (.034, .012, L), DARK, (th + 2.5, 0, 0)))   # colored spine strip
        else:                                                                     # blade: tapers toward tip
            t = (th - 45) / 55; w = .055 * (1 - t) + .008
            sk.append(mk(KN, C + u * (R - w / 2), (.012, w, L), DARK, (th + 2.5, 0, 0)))
    for th in (52, 62, 72):                                                       # serrations at blade base
        a = math.radians(th); u = Vec3(0, math.cos(a), math.sin(a)); C = Vec3(0, -R, 0) + O
        sk.append(mk(KN, C + u * (R - .06), (.012, .026, .024), DARK, (th + 30, 0, 0)))
    # hand: index finger through ring
    hand(k, (.07, -.1, -.07), 1, .95)
    mk(k, (.03, 0, 0), (.11, .022, .022), GLOVE)                                  # finger through ring
    mk(k, (.07, -.045, -.03), (.03, .07, .03), GLOVE, (-20, 0, 0))                # finger base
    for x in (.04, .07, .1): mk(k, (x, -.15, -.04), (.026, .05, .05), GLOVE)      # curled fingers
    arm(k, (.08, -.12, -.13), (.2, -.36, -.5), .085)
    return k, sk, None


def build_smg():  # compact SMG: short receiver, angled magazine, folding stock
    r = Entity(parent=vm); sk = []
    sk += [mk(r, (0, .005, .1), (.075, .1, .36), DARK), mk(r, (0, -.005, .33), (.07, .07, .14), DARK)]
    mk(r, (0, .005, .46), (.03, .03, .14), DARK); mk(r, (0, .005, .55), (.045, .045, .06), DARK)   # barrel + suppressor
    mk(r, (0, .02, -.09), (.06, .09, .18), DARK); mk(r, (0, .065, .06), (.028, .03, .3), GLOVE)    # rear receiver + rail
    mk(r, (0, -.02, -.22), (.035, .07, .035), DARK)                                               # stock arm
    mk(r, (0, -.15, .07), (.045, .22, .07), DARK, (-16, 0, 0))                                    # magazine
    mk(r, (0, -.1, -.01), (.03, .06, .05), DARK)                                                  # trigger housing
    mk(r, (0, -.115, -.09), (.045, .12, .07), DARK, (-14, 0, 0))                                  # grip
    hand(r, (.02, -.12, -.09)); hand(r, (0, -.08, .3), -1)
    arm(r, (.02, -.13, -.16), (.25, -.36, -.8)); arm(r, (0, -.1, .27), (-.3, -.38, -.05))
    f = mk(r, (0, .005, .6), (.09, .09, .01), color.yellow); f.enabled = False
    return r, sk, f


def build_shotgun():  # pump-action: long barrel, sliding forend, solid stock
    r = Entity(parent=vm); sk = []
    sk += [mk(r, (0, 0, .1), (.085, .1, .5), DARK), mk(r, (0, -.02, -.3), (.08, .13, .34), DARK, (-6, 0, 0))]
    mk(r, (0, .03, .55), (.045, .045, .7), DARK)                                                 # barrel
    mk(r, (0, -.03, .5), (.035, .035, .6), DARK)                                                 # magazine tube
    sk.append(mk(r, (0, -.04, .33), (.075, .07, .2), DARK))                                      # pump forend
    mk(r, (0, .05, -.2), (.08, .03, .2), GLOVE)                                                  # cheek rest
    mk(r, (0, -.1, .05), (.03, .05, .08), DARK)                                                  # trigger guard
    hand(r, (.03, -.1, -.1)); hand(r, (0, -.08, .34), -1, 1.05)
    arm(r, (.03, -.11, -.17), (.26, -.36, -.8)); arm(r, (0, -.1, .3), (-.3, -.38, -.05))
    f = mk(r, (0, .03, .92), (.12, .12, .01), color.yellow); f.enabled = False
    return r, sk, f


def build_deagle():  # heavy pistol: thick slide, long grip
    r = Entity(parent=vm); sk = []
    sk += [mk(r, (0, .03, .1), (.085, .12, .36), DARK)]
    mk(r, (0, -.03, .08), (.085, .09, .3), DARK)
    mk(r, (0, -.13, -.02), (.075, .2, .1), DARK, (-14, 0, 0))
    mk(r, (0, -.2, -.04), (.065, .08, .08), DARK, (-14, 0, 0))
    mk(r, (0, -.07, .07), (.03, .05, .08), DARK)
    mk(r, (.05, -.13, -.02), (.012, .17, .085), GLOVE)                                           # grip panel
    mk(r, (0, .08, .33), (.04, .04, .03), DARK)
    hand(r, (0, -.1, 0)); hand(r, (-.04, -.12, .1), -1, .9)
    arm(r, (0, -.1, -.07), (.22, -.36, -.72)); arm(r, (-.04, -.13, .04), (-.3, -.4, -.4))
    f = mk(r, (0, .03, .38), (.1, .1, .01), color.yellow); f.enabled = False
    return r, sk, f


def sk(n, c, tex=None): return dict(name=n, color=color.hex(c), texture=tex, hex=c)


WDESC = {
    'rifle': 'Automatic. Balanced at medium range; accuracy drops while moving.',
    'pistol': 'Semi-automatic. Quick to draw, ideal as a sidearm.',
    'awp': 'One-shot sniper. Pinpoint accuracy when scoped, bolt-action after each shot.',
    'knife': 'Melee. Left click slash (35), right click stab (60, backstab 100). Y to spin.',
    'smg': 'Very fast automatic. Low damage and low recoil. Right click: red dot sight (zoom).',
    'shotgun': 'Pump-action. 8 pellets per shot: lethal at close range, ineffective at distance. Pump after each shot.',
    'deagle': 'Heavy pistol. Slow but very powerful; one headshot kills.',
}
W = {
    'rifle': dict(label='Rifle', owned=False, build=build_rifle, mag=30, ammo=30, rate=.12, dmg=20, spread=.008, kick=.9, auto=True,
                  snd='rifle', skins=[sk('Factory', '#4a4f57'), sk('Red Web', '#c0392b', 'brick'), sk('Blue Steel', '#2e86de', 'noise'),
                                      sk('Gold Plated', '#d4af37'), sk('Neon Green', '#39ff14', 'white_cube'),
                                      sk('Night Camo', '#2f3b2a', 'noise'), sk('Hex Wave', '#1d4f8a'), sk('Lava Crack', '#1a0500'),
                                      sk('Galaxy', '#0b0a24'), sk('Carbon', '#15171a')]),
    'pistol': dict(label='Pistol', owned=True, build=build_pistol, mag=12, ammo=12, rate=.25, dmg=25, spread=.005, kick=.9, auto=False,
                   snd='pistol', skins=[sk('Factory', '#55585e'), sk('Ocean', '#1f6fb2', 'noise'), sk('Blood Red', '#a3121a'),
                                        sk('Gold', '#d4af37'), sk('Purple Night', '#6a2c91', 'noise'), sk('Chrome', '#8a929c'),
                                        sk('Circuit', '#071a12'), sk('Glitch', '#101010'), sk('Copper', '#7a3b1e')]),
    'awp': dict(label='AWP', owned=False, build=build_awp, mag=5, ammo=5, rate=1.6, dmg=115, spread=.07, kick=2.2, auto=False,
                snd='awp', skins=[sk('Factory', '#3b4048'), sk('Forest', '#3f5a34', 'noise'), sk('Ice', '#8fd3f4', 'noise'),
                                  sk('Red Dragon', '#a3121a', 'brick'), sk('Gold', '#d4af37'), sk('Marble King', '#e8e4dc'),
                                  sk('Blood Lava', '#200000'), sk('Night Galaxy', '#05020f'), sk('Polar Chrome', '#6d8ea6')]),
    'knife': dict(label='Karambit', owned=True, build=build_knife, mag=0, ammo=0,
                  skins=[sk('Steel', '#b8c0c8'), sk('Fade', '#c04bd6'), sk('Doppler', '#2aa5ff'), sk('Tiger Tooth', '#e0a020'),
                         sk('Crimson Web', '#b01020', 'brick'), sk('Gold', '#d4af37'), sk('Cosmic', '#0a0520'),
                         sk('Hex Steel', '#2a2f38'), sk('Marble', '#202020')]),
    'smg': dict(label='SMG', owned=False, build=build_smg, mag=30, ammo=30, rate=.09, dmg=12, spread=.011, kick=.55, auto=True,
                snd='smg', skins=[sk('Factory', '#4a4f57'), sk('Pink Pop', '#ff5fa2'), sk('Desert Camo', '#c2a878'),
                                  sk('Blue Neon', '#00b7ff'), sk('Urban', '#4a4f57'), sk('Wave Gold', '#d4af37')]),
    'shotgun': dict(label='Shotgun', owned=False, build=build_shotgun, mag=6, ammo=6, rate=.85, dmg=8, spread=.075, kick=2.0, auto=False,
                    pellets=8, snd='shotgun', skins=[sk('Factory', '#4a4f57'), sk('Oak', '#7a4a22'), sk('Red Stripe', '#8a1212'),
                                                     sk('Hex Gray', '#3a3f48'), sk('Gold Fire', '#c08a1a')]),
    'deagle': dict(label='Deagle', owned=False, build=build_deagle, mag=7, ammo=7, rate=.45, dmg=34, spread=.006, kick=1.3, auto=False,
                   snd='deagle', skins=[sk('Factory', '#4a4a52'), sk('Black Chrome', '#202228'), sk('Space', '#0b0a24'),
                                        sk('Magma', '#1a0500'), sk('Gold Spark', '#d4af37'), sk('Hex Blue', '#1b3f6b')]),
}
for k, w in W.items():
    w['root'], w['parts'], w['flash'] = w['build'](); w['si'] = 0; w['root'].enabled = False


SKIN_STYLE = {'Red Web': ('web', '#c0392b', '#1a0a0a'), 'Blue Steel': ('brushed', '#2e86de', '#bfe0ff'),
              'Gold Plated': ('gold', '#b8860b', '#fff3b0'), 'Gold': ('gold', '#b8860b', '#fff3b0'),
              'Neon Green': ('neon', '#39ff14', '#06200a'), 'Night Camo': ('camo', '#2f3b2a', '#10170e'),
              'Ocean': ('wave', '#1f6fb2', '#7fdcff'), 'Blood Red': ('splatter', '#a3121a', '#2a0305'),
              'Purple Night': ('fade', '#4a1c6b', '#0d0518'), 'Forest': ('camo', '#3f5a34', '#1a2815'),
              'Ice': ('ice', '#8fd3f4', '#ffffff'), 'Red Dragon': ('scales', '#7a0e14', '#ff8a3d'),
              'Fade': ('fade', '#c04bd6', '#ffb347'), 'Doppler': ('doppler', '#1b78d8', '#9b30e0'),
              'Tiger Tooth': ('tiger', '#e0a020', '#2a1500'), 'Crimson Web': ('web', '#b01020', '#0a0000')}
SKIN_STYLE.update({
    'Hex Wave': ('hex', '#1d4f8a', '#7fc8ff'), 'Lava Crack': ('lava', '#1a0500', '#ff6a1a'),
    'Galaxy': ('galaxy', '#0b0a24', '#9b7bff'), 'Carbon': ('carbon', '#15171a', '#3a3f48'),
    'Chrome': ('chrome', '#8a929c', '#f2f6fa'), 'Circuit': ('circuit', '#071a12', '#29ff9a'),
    'Glitch': ('glitch', '#101010', '#ff2a8a'), 'Copper': ('marble', '#7a3b1e', '#e8a060'),
    'Marble King': ('marble', '#e8e4dc', '#6b6b78'), 'Blood Lava': ('lava', '#200000', '#ff2a00'),
    'Night Galaxy': ('galaxy', '#05020f', '#ff7ae0'), 'Polar Chrome': ('chrome', '#6d8ea6', '#e6f7ff'),
    'Cosmic': ('galaxy', '#0a0520', '#ffd27a'), 'Hex Steel': ('hex', '#2a2f38', '#9fb8d6'),
    'Marble': ('marble', '#202020', '#e0e0ff'),
    'Pink Pop': ('stripes', '#ff5fa2', '#fff0f7'), 'Desert Camo': ('camo', '#c2a878', '#6b5a3a'),
    'Blue Neon': ('neon', '#00b7ff', '#06121f'), 'Urban': ('camo', '#4a4f57', '#2b2e33'),
    'Wave Gold': ('wave', '#d4af37', '#fff3b0'),
    'Oak': ('stripes', '#7a4a22', '#3a2010'), 'Red Stripe': ('stripes', '#8a1212', '#ffd9b0'),
    'Hex Gray': ('hex', '#3a3f48', '#9aa6b5'), 'Gold Fire': ('gold', '#c08a1a', '#ffe7a0'),
    'Black Chrome': ('chrome', '#202228', '#8a929c'), 'Space': ('galaxy', '#0b0a24', '#9b7bff'),
    'Magma': ('lava', '#1a0500', '#ff8a3a'), 'Gold Spark': ('gold', '#d4af37', '#fff3b0'),
    'Hex Blue': ('hex', '#1b3f6b', '#6aa8ff'),
})
_tex_cache = {}


def skin_img(pat, base, acc):
    from PIL import Image, ImageDraw, ImageColor, ImageChops
    S = 256; rng = random.Random(sum(map(ord, pat + base + acc))); B, A = ImageColor.getrgb(base), ImageColor.getrgb(acc)
    lerp = lambda a, b, t: tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
    im = Image.new('RGB', (S, S), B); d = ImageDraw.Draw(im)
    if pat == 'camo':
        for _ in range(46):
            x, y, r = rng.randrange(S), rng.randrange(S), rng.randrange(9, 24)
            c = rng.choice([A, lerp(B, A, .5), lerp(B, (0, 0, 0), .35), lerp(B, (140, 120, 80), .25)]); d.ellipse((x - r, y - r // 2, x + r, y + r // 2), fill=c)
    elif pat == 'tiger':
        for x in range(-S, S, 20):
            w = rng.randrange(4, 10); d.polygon([(x, 0), (x + w, 0), (x + 50 + w, S), (x + 50, S)], fill=A)
    elif pat == 'web':
        for _ in range(16):
            d.line((rng.randrange(S), rng.randrange(S), rng.randrange(S), rng.randrange(S)), fill=A, width=2)
        for r in (14, 30, 46): d.ellipse((S // 2 - r, S // 2 - r, S // 2 + r, S // 2 + r), outline=A, width=1)
    elif pat in ('fade', 'doppler'):
        for y in range(S):
            for x in range(0, S, 2):
                t = ((x + y) / (2 * S)); c = lerp(B, A, t) if pat == 'fade' else lerp(lerp(B, A, t), (255, 255, 255), .15 * math.sin(x / 9) ** 2)
                d.rectangle((x, y, x + 1, y), fill=c)
        if pat == 'doppler':
            for _ in range(8):
                x, y, r = rng.randrange(S), rng.randrange(S), rng.randrange(8, 20); d.ellipse((x - r, y - r, x + r, y + r), fill=lerp(B, (20, 220, 200), .5))
    elif pat == 'ice':
        for _ in range(300):
            x, y = rng.randrange(S), rng.randrange(S); d.point((x, y), fill=lerp(B, A, rng.random()))
        for _ in range(8): d.line((rng.randrange(S), rng.randrange(S), rng.randrange(S), rng.randrange(S)), fill=A, width=1)
    elif pat == 'scales':
        for row in range(0, S + 16, 12):
            for x in range((row // 12 % 2) * 8, S + 16, 16): d.arc((x - 10, row - 10, x + 10, row + 10), 0, 180, fill=A, width=2)
    elif pat == 'neon':
        d.rectangle((0, 0, S, S), fill=A)
        for p in range(0, S, 16): d.line((p, 0, p, S), fill=B, width=3); d.line((0, p, S, p), fill=B, width=3)
    elif pat == 'gold':
        for y in range(S):
            t = .5 + .5 * math.sin(y / 11.0); d.line((0, y, S, y), fill=lerp(B, A, t * .8))
    elif pat == 'brushed':
        for y in range(S): d.line((0, y, S, y), fill=lerp(B, A, rng.random() * .22))
    elif pat == 'wave':
        for y in range(0, S, 12):
            pts = [(x, y + 5 * math.sin(x / 10 + y)) for x in range(0, S, 4)]; d.line(pts, fill=A, width=2)
    elif pat == 'splatter':
        for _ in range(40):
            x, y, r = rng.randrange(S), rng.randrange(S), rng.randrange(2, 12); d.ellipse((x - r, y - r, x + r, y + r), fill=A)
    elif pat == 'hex':
        rr = 20; hh = rr * math.sqrt(3)
        for row in range(-1, int(S / hh) + 2):
            for col in range(-1, int(S / (rr * 1.5)) + 2):
                cx = col * rr * 1.5; cy = row * hh + (hh / 2 if col % 2 else 0)
                pts = [(cx + rr * math.cos(math.radians(60 * k)), cy + rr * math.sin(math.radians(60 * k))) for k in range(6)]
                d.polygon(pts, fill=lerp(B, A, .1 + .3 * rng.random()), outline=A)
    elif pat == 'stripes':
        for i in range(-S, 2 * S, 40):
            d.polygon([(i, 0), (i + 18, 0), (i + 18 + S, S), (i + S, S)], fill=A)
    elif pat in ('marble', 'lava'):
        px = im.load()
        for y in range(S):
            for x in range(S):
                v = math.sin(x / 23.0 + 2.2 * math.sin(y / 31.0) + 1.3 * math.sin((x + y) / 47.0))
                px[x, y] = lerp(B, A, .5 + .5 * v) if pat == 'marble' else lerp(B, A, max(0.0, 1 - abs(v) / .08) ** 2)
    elif pat == 'galaxy':
        px = im.load()
        for y in range(S):
            for x in range(S):
                neb = max(0.0, min(1.0, .5 + .5 * math.sin(x / 37.0 + math.sin(y / 29.0)) * math.cos(y / 41.0)))
                px[x, y] = lerp(B, A, .35 * neb)
        for _ in range(180):
            d.point((rng.randrange(S), rng.randrange(S)), fill=rng.choice([(255, 255, 255), (200, 220, 255), A]))
    elif pat == 'chrome':
        for y in range(S):
            d.line((0, y, S, y), fill=lerp(B, A, (.5 + .5 * math.sin(y / 10.0)) ** 3))
    elif pat == 'carbon':
        for y in range(0, S, 8):
            for x in range(0, S, 8):
                t = .55 if (y // 8) % 2 == 0 else .3
                d.rectangle((x, y, x + 7, y + 7), fill=lerp(B, A, t if (x // 8 + y // 8) % 2 else t * .6))
    elif pat == 'glitch':
        for _ in range(28):
            x, y = rng.randrange(S), rng.randrange(S)
            d.rectangle((x, y, x + rng.randrange(14, 110), y + rng.randrange(3, 16)), fill=rng.choice([A, lerp(B, A, .5), (255, 255, 255)]))
        for y in range(0, S, 4): d.line((0, y, S, y), fill=lerp(B, (0, 0, 0), .35))
    elif pat == 'circuit':
        for _ in range(24):
            x, y = rng.randrange(S), rng.randrange(S)
            for _s in range(rng.randrange(4, 9)):
                nx, ny = x + rng.choice([-16, 16, 0, 0]), y + rng.choice([-16, 16, 0, 0])
                d.line((x, y, nx, ny), fill=A, width=2); x, y = nx, ny
            d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=A)
    # light grain: subtle sheen texture on metal and surface
    n = Image.effect_noise((S, S), 60).point(lambda v: max(0, min(255, int(240 + (v - 128) * .2))))
    im = ImageChops.multiply(im, Image.merge('RGB', (n, n, n)))
    return im


def skin_tex(pat, base, acc):
    key = (pat, base, acc)
    if key not in _tex_cache: _tex_cache[key] = Texture(skin_img(pat, base, acc))
    return _tex_cache[key]


def apply_skin(k):
    w = W[k]; s = w['skins'][w['si']]; st = SKIN_STYLE.get(s['name'])
    if not st:  # factory/steel: brushed metal
        h = s['hex'].lstrip('#'); rgb = [min(255, int(h[i:i + 2], 16) + 70) for i in (0, 2, 4)]
        st = ('brushed', s['hex'], '#%02x%02x%02x' % tuple(rgb))
    for e in w['parts']:
        e.texture = skin_tex(*st); e.color = color.white


for k in W: apply_skin(k)
BASE = {'rifle': ((.2, -.24, .55), (0, -5, 0)), 'pistol': ((.28, -.25, .5), (0, 0, 0)), 'knife': ((.3, -.12, .6), (0, -18, 0)), 'awp': ((.3, -.3, .6), (0, 0, 0)), 'smg': ((.2, -.24, .55), (0, -3, 0)), 'shotgun': ((.22, -.22, .55), (0, -3, 0)), 'deagle': ((.2, -.2, .48), (0, -3, 0))}
cur = 'pistol'
anim = dict(name=None, t=0.0, dur=1.0, cb=None, cb_t=0.0, side=1)


def start_anim(name, dur, cb=None, cb_t=0, side=1):
    anim.update(name=name, t=0.0, dur=dur, cb=cb, cb_t=cb_t, side=side)


def select(k):
    global cur
    if k == cur: return
    if not W[k]['owned']: flash_msg('You don't own this - B: shop', .8); return
    set_scope(False); state['reloading'] = False; state['kspin'] = False; W[cur]['root'].enabled = False; cur = k; W[cur]['root'].enabled = True
    start_anim('draw', .45); play('draw', .5)


W[cur]['root'].enabled = True


kn_spin = Vec3(0, 0, 0); kn_off = Vec3(0, 0, 0)


def _kf(t, keys):  # smooth (smoothstep) interpolation between keyframes
    for (t0, a), (t1, b) in zip(keys, keys[1:]):
        if t <= t1:
            u = (t - t0) / (t1 - t0); e = u * u * (3 - 2 * u)
            return [x + (y - x) * e for x, y in zip(a, b)]
    return list(keys[-1][1])


# left click: fast diagonal slash from wrist, instant return (dx, dy, dz, rx, rz)
SLASH_K = [(0, (0, 0, 0, 0, 0)), (.1, (-.1, .02, .05, -10, 30)), (.19, (.14, -.05, .08, -15, -55)), (.32, (0, 0, 0, 0, 0))]
# right click: pull back-ready, hard forward stab, recover (dz, dy, rx)
STAB_K = [(0, (0, 0, 0)), (.28, (-.1, .07, 25)), (.5, (.36, -.04, -30)), (.66, (.36, -.04, -30)), (.9, (0, 0, 0))]


def pose():
    global kn_spin, kn_off
    kn_spin = Vec3(0, 0, 0); kn_off = Vec3(0, 0, 0)
    p, r = Vec3(*BASE[cur][0]), Vec3(*BASE[cur][1]); n = anim['name']
    if n:
        t = min(1, anim['t'] / anim['dur']); s = math.sin(math.pi * t); sm = t * t * (3 - 2 * t)
        if n == 'draw': e = 1 - t; p.y -= .6 * e; r.x += 50 * e
        elif n == 'reload': p.y -= .25 * s; r.x += 35 * s; r.z += 15 * s
        elif n == 'slash':
            sd = anim['side']; dx, dy, dz, rx, rz = _kf(anim['t'], SLASH_K)
            p.x += sd * dx; p.y += dy; p.z += dz; r.x += rx; r.z += sd * rz
        elif n == 'bolt': p.z -= .1 * s; p.y -= .02 * s; r.z += 40 * s  # bolt: pulled back then pushed forward (duration = fire cooldown)
        elif n == 'stab': dz, dy, dr = _kf(anim['t'], STAB_K); p.z += dz; p.y += dy; r.x += dr  # ready → stab → recover
        elif n == 'inspect' and cur == 'knife': p.x -= .05 * s; r.y += 30 * s
        elif n == 'inspect': p.x -= .12 * s; p.y += .06 * s; p.z -= .05 * s; r.y += -55 * s; r.z += 30 * s; r.x += 18 * s
    return p, r


# ================================================================ HUD
CROSS_STYLES = [('Cross', 'lines'), ('Dot', 'dot'), ('Cross + Dot', 'both'), ('Off', 'none')]
CROSS_COLORS = [('White', color.white), ('Green', color.lime), ('Blue', color.cyan), ('Red', color.red), ('Yellow', color.yellow)]
crosshair_dot = Entity(parent=camera.ui, model='quad', scale=.0014, color=color.white, z=-.01)
crosshair = [Entity(parent=camera.ui, model='quad', scale=sc, position=ps, color=color.white)
             for sc, ps in (((.012, .002), (-.012, 0)), ((.012, .002), (.012, 0)), ((.002, .012), (0, .012)), ((.002, .012), (0, -.012)))]
hud = Text(position=(-.86, .47), scale=1.05, color=color.white)
msg = Text(text='', origin=(0, 0), scale=2.2, color=color.red, y=.15)
hitm = Text(text='X', origin=(0, 0), scale=1.6, color=color.white, enabled=False)
hurt = Entity(parent=camera.ui, model='quad', scale=(2, 1), color=color.red); hurt.alpha = 0

# ---- RADAR (top-right corner, tactical mini-map) ----
RADAR_POS, RADAR_R, RADAR_RANGE = Vec2(.72, .4), .11, 45  # screen pos, radius, range in metres
radar_bg = Entity(parent=camera.ui, model='circle', scale=RADAR_R * 2, position=RADAR_POS, color=color.black, z=.01); radar_bg.alpha = .55
radar_player = Entity(parent=camera.ui, model='quad', scale=.012, position=RADAR_POS, color=color.cyan, z=-.01)
RADAR_MAX_DOTS = 30
radar_dots = [Entity(parent=camera.ui, model='quad', scale=.009, color=color.red, z=-.01, enabled=False) for _ in range(RADAR_MAX_DOTS)]


def update_radar():
    if state['menu'] or state['shop'] or state.get('inv'):
        radar_bg.enabled = radar_player.enabled = False
        for d in radar_dots: d.enabled = False
        return
    radar_bg.enabled = radar_player.enabled = True
    yaw = math.radians(player.rotation_y)
    for i, d in enumerate(radar_dots):
        if i >= len(bots) or bots[i].dead:
            d.enabled = False; continue
        b = bots[i]; rel = Vec3(b.x - player.x, 0, b.z - player.z); dist = rel.length()
        if dist > RADAR_RANGE or not (b.sees or dist < 14):
            d.enabled = False; continue
        # rotate relative to player's facing direction (north = forward)
        rx = rel.x * math.cos(yaw) - rel.z * math.sin(yaw); rz = rel.x * math.sin(yaw) + rel.z * math.cos(yaw)
        d.position = RADAR_POS + Vec2(rx, rz) * (RADAR_R / RADAR_RANGE); d.color = color.orange if b.state == 'combat' else color.red
        d.enabled = True


def set_text(t, s):  # Text.text rebuilds geometry on every assignment; skip if unchanged
    if getattr(t, '_cc_last', None) != s: t._cc_last = s; t.text = s


from PIL import Image, ImageDraw


def _scope_texture():  # glowing orange arcs on both sides only (no blur, doesn't overflow edges)
    S = 1024; cx = cy = S // 2; R = S * .33; T = S * .02; tm = 58

    def crescent(scale, col):
        layer = Image.new('RGBA', (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(layer)
        for side in (-1, 1):
            outer, inner = [], []
            for a in range(-tm, tm + 1):
                t = T * scale * max(.02, math.cos(math.radians(90 * a / tm))) ** .8
                ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
                outer.append((cx + side * (R + t) * ca, cy + (R + t) * sa)); inner.append((cx + side * (R - t) * ca, cy + (R - t) * sa))
            d.polygon(outer + inner[::-1], fill=col)
        return layer
    im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    for sc, col in ((3.2, (255, 80, 0, 22)), (2.8, (255, 80, 0, 26)), (2.4, (255, 90, 0, 32)), (2.0, (255, 100, 10, 48)),
                    (1.7, (255, 120, 15, 90)), (1.4, (255, 140, 20, 170)), (1.1, (255, 175, 35, 255)), (.75, (255, 220, 100, 255)), (.4, (255, 248, 210, 255))):
        im = Image.alpha_composite(im, crescent(sc, col))
    im.putalpha(im.getchannel('A').point(lambda a: 0 if a < 5 else a))
    return Texture(im)


scope_img = Entity(parent=camera.ui, model='quad', texture=_scope_texture(), scale=(.25, .25), z=-.5, enabled=False)
scope_dot = Entity(parent=camera.ui, model='quad', color=color.red, scale=.006, z=-.7, enabled=False)


def _awp_square():  # classic sniper scope: thin crosshair, thick outer lines, mil dots
    S = 1024; c = S // 2; R = S // 2 - 6; k = (0, 0, 0, 255)
    im = Image.new('RGBA', (S, S), k); d = ImageDraw.Draw(im); d.ellipse((c - R, c - R, c + R, c + R), fill=(0, 0, 0, 0))
    d.ellipse((c - R, c - R, c + R, c + R), outline=k, width=6); n = int(.3 * R)
    d.line((c - R, c, c - n, c), fill=k, width=10); d.line((c + n, c, c + R, c), fill=k, width=10)
    d.line((c, c - R, c, c - n), fill=k, width=10); d.line((c, c + n, c, c + R), fill=k, width=10)
    d.line((c - R, c, c + R, c), fill=k, width=2); d.line((c, c - R, c, c + R), fill=k, width=2)
    for m in (.4, .5, .6, .7):
        for sx, sy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            px, py = c + sx * m * R, c + sy * m * R; d.ellipse((px - 4, py - 4, px + 4, py + 4), fill=k)
    return im


def _awp_texture(aspect):  # fullscreen-compatible: black background at screen aspect, scope circle in center
    sq = _awp_square(); S = sq.height; W_ = int(S * aspect)
    im = Image.new('RGBA', (W_, S), (0, 0, 0, 255)); im.paste(sq, ((W_ - S) // 2, 0))
    return Texture(im)


awp_img = Entity(parent=camera.ui, model='quad', texture=_awp_texture(window.aspect_ratio), scale=(window.aspect_ratio, 1), z=-.5, enabled=False)
awp_dot = Entity(parent=camera.ui, model='quad', color=color.red, scale=.007, z=-.8, enabled=False)


def set_scope(v): state['scoped'] = int(v)


def cycle_scope():
    if cur not in ('rifle', 'pistol', 'awp', 'smg'): return   # no scope on shotgun or deagle
    set_scope((state['scoped'] + 1) % (3 if cur == 'awp' else 2))


def flash_msg(t, d=.6):
    msg.text = t; invoke(setattr, msg, 'text', '', delay=d)


def hit_marker(head=False):
    hitm.color = color.red if head else color.white; hitm.enabled = True
    invoke(setattr, hitm, 'enabled', False, delay=.12); play('tick', .5)


# ================================================================ HIT SYSTEM
BOT_S = 1.25  # enemy height multiplier
HIT = [(Vec3(0, 1.77, 0), .23, 6), (Vec3(0, 1.3, 0), .27, 1), (Vec3(0, .95, 0), .26, 1),
       (Vec3(0, .6, 0), .21, .75), (Vec3(0, .25, 0), .2, .7)]


HIT = [(o * BOT_S, r * BOT_S, m) for o, r, m in HIT]


WALL_DMG = .45  # damage multiplier for bullets penetrating walls (wallbang)


def trace(o, d, maxd):
    """Nearest hit + wall. pen=True: hit is behind a wall (wallbang, reduced damage)."""
    wall = raycast(o, d, distance=maxd, ignore=[player]); wt = wall.distance if wall.hit else maxd
    best = None
    for b in bots:
        if b.dead or getattr(b, 'team_skip', False): continue
        for off, r, m in HIT:
            oc = b.position + off - o; tca = oc.dot(d)
            if tca < 0: continue
            d2 = oc.dot(oc) - tca * tca
            if d2 > r * r: continue
            t = tca - math.sqrt(r * r - d2)
            if t < maxd and (best is None or t < best[1]): best = (b, t, m)
    pen = best is not None and wall.hit and best[1] > wt
    return best, wall, pen


def blood(p):
    for _ in range(BLOOD_N):
        e = Entity(model='cube', position=p, scale=.05, color=color.red)
        e.animate_position(p + Vec3(random.uniform(-.5, .5), random.uniform(-.1, .6), random.uniform(-.5, .5)), duration=.35)
        destroy(e, delay=.4)


def decal(hit):
    try:
        e = Entity(model='quad', position=hit.world_point + hit.normal * .03, scale=.12, color=color.black, double_sided=True)
        e.alpha = .7; e.look_at(e.position + hit.normal); decals.append(e)
        if len(decals) > DECAL_MAX: destroy(decals.pop(0))
    except Exception:
        pass


def hurt_player(n):
    state['wave_dmg'] += n; state['streak'] = 0
    if state['armor'] > 0:  # armor absorbs half the damage
        a = min(state['armor'], n * .5); state['armor'] -= a; n -= a
    state['hp'] -= int(round(n)); hurt.alpha = .35; play('hurt', .5)
    if state['hp'] <= 0 and not state['dead']:
        state['dead'] = True; set_scope(False); save_prof(); msg.text = 'YOU DIED - R: restart, Esc: menu'


def fire_gun():
    w = W[cur]
    if cur == 'knife' or state['dead'] or state['reloading'] or anim['name'] == 'draw' or state['cool'] > 0: return
    if w['ammo'] <= 0: start_reload(); return
    w['ammo'] -= 1; state['cool'] = w['rate']; state['kick'] = min(.3, w['kick'] * .12)
    play(w['snd'], .6); make_noise(player.position, 70)
    w['flash'].enabled = True; invoke(setattr, w['flash'], 'enabled', False, delay=.045)
    aim = (camera.forward, camera.right, camera.up); was_scoped = state['scoped']  # get direction BEFORE recoil
    player.camera_pivot.rotation_x -= w['kick']; state['recoil'] += w['kick']; player.rotation_y += random.uniform(-.06, .06)
    mv = any(held_keys[k] for k in 'wasd'); hs = player.hspeed(); s = (w['spread'] + min(.03, .0045 * hs) - (.003 if state['crouch'] else 0)) * (.25 if state['scoped'] else 1)
    if cur == 'awp':  # very inaccurate unscoped, pinpoint when scoped; bolt after every shot
        s = min(.05, .007 * hs) if state['scoped'] else .07 + min(.04, .006 * hs)
        set_scope(0); start_anim('bolt', w['rate'])  # bolt animation lasts for the fire cooldown duration
    if cur == 'shotgun': start_anim('bolt', w['rate'] * .8)   # pump pulled back and pushed forward
    for _ in range(w.get('pellets', 1)):   # each pellet is its own raycast for shotgun
        d = (aim[0] + aim[1] * random.uniform(-s, s) + aim[2] * random.uniform(-s, s)).normalized()
        best, wall, pen = trace(camera.world_position, d, 200)
        if wall.hit and (not best or pen): decal(wall)                   # bullet decal on wall (also visible on wallbang)
        if best:
            b, t, m = best; blood(camera.world_position + d * t); hit_marker(m >= 3)
            if m >= 3: flash_msg('HEADSHOT', .4)
            if pen: flash_msg('WALLBANG', .4)
            state['ctx'] = dict(weapon=cur, head=m >= 3, dist=t, quiet=state['quiet'], scoped=was_scoped, wall=pen)
            b.take(w['dmg'] * m * (WALL_DMG if pen else 1))


def knife_hit(dmg, rng):
    best, _, pen = trace(camera.world_position, camera.forward, rng)
    if not best or best[1] > rng or pen: return
    b = best[0]; v = Vec3(b.x - player.x, 0, b.z - player.z)
    if v.length() > .01: v = v.normalized()
    f = Vec3(math.sin(math.radians(b.rotation_y)), 0, math.cos(math.radians(b.rotation_y)))
    back = f.dot(v) > .3
    if back: dmg = 100; flash_msg('BACKSTAB!', .5)
    state['ctx'] = dict(weapon='knife', back=back, dist=best[1], quiet=state['quiet'])
    play('knife_hit', .9); blood(b.position + Vec3(0, 1.3 * BOT_S, 0)); hit_marker(); b.take(dmg)


def slash_fx(side):
    for k in range(3):
        e = Entity(parent=camera.ui, model='quad', scale=(.55, .008 + .004 * k), color=color.white,
                   rotation_z=-side * (28 + k * 6), position=(side * .3, -.02 * k, 0)); e.alpha = .7
        e.animate_x(-side * .3, duration=.18, curve=curve.out_quad); e.fade_out(duration=.22); destroy(e, delay=.26)


def melee(kind):
    if cur != 'knife' or anim['name'] or state['dead']: return
    if kind == 'slash':
        state['side'] = -state['side']; sd = state['side']; play('swing', .8)
        start_anim('slash', .32, lambda: knife_hit(35, 2.6), .19, sd); slash_fx(sd)
    else:
        play('swing', .9); start_anim('stab', .9, lambda: knife_hit(60, 2.4), .5)
    make_noise(player.position, 10)


def finish_reload():
    W[cur]['ammo'] = W[cur]['mag']; state['reloading'] = False


def start_reload():
    w = W[cur]
    if cur == 'knife' or state['reloading'] or w['ammo'] == w['mag'] or anim['name']: return
    set_scope(False); state['reloading'] = True; play('reload', .8); start_anim('reload', 1.6, finish_reload, 1.5)


# ================================================================ BOTS (AI)
SKIN_TONE, HELM, VEST, PANTS, BOOT = (color.hex(c) for c in ('#d9a577', '#222a20', '#25272b', '#3a3329', '#17130f'))


SHIRTS = ['#3d4a2f', '#4a3f2b', '#2f3a4a', '#5a2f2f', '#6b6b5a', '#2b4a48', '#7a6a3a', '#3a3a3a']
PANT_C = ['#3a3329', '#4b4a3c', '#2c3340', '#5a4a36', '#1f1f22']
HELM_C = ['#222a20', '#101010', '#4a4f2e', '#6b2a1e', '#2a3550']
VEST_C = ['#25272b', '#3b2e1e', '#1d2a1d', '#4a4a4a']
SKIN_C = ['#d9a577', '#b57b52', '#8d5a3b', '#f1c9a0', '#6e4630']
BOOT_C = ['#17130f', '#2a2118', '#0d0d0d']


class Bot(Entity):
    def __init__(self, pos):
        super().__init__(position=pos, rotation_y=random.uniform(0, 360), scale=BOT_S)
        self.hp, self.dead, self.state, self.path = 100, False, 'patrol', []
        self.wait, self.phase, self.amp = random.uniform(0, 3), random.random() * 6, 0.0
        self.shoot_t, self.react, self.burst, self.last_known = 0.0, 0.0, 0, None
        self.search_t, self.strafe, self.strafe_t = 0.0, random.choice([-1, 1]), 1.0
        self.think, self.sees, self.repath = random.random() * .2, False, (len(bots) % 10) * .1
        # each enemy has unique outfit: shirt, pants, helmet/beanie, vest, skin tone, boot color randomized
        U = color.hex(random.choice(SHIRTS)); PT = color.hex(random.choice(PANT_C)); HL = color.hex(random.choice(HELM_C))
        VS = color.hex(random.choice(VEST_C)); ST = color.hex(random.choice(SKIN_C)); BT = color.hex(random.choice(BOOT_C))
        B = lambda pos, sc, col, par=None: Entity(parent=par or self, model='cube', position=pos, scale=sc, color=col)
        B((0, 1.2, 0), (.46, .62, .26), U)
        if random.random() < .7: B((0, 1.28, .02), (.5, .4, .3), VS)              # some enemies have a vest
        if random.random() < .4: B((0, 1.2, -.22), (.36, .5, .14), DARK)          # backpack
        B((0, 1.72, 0), (.22, .25, .22), ST)
        if random.random() < .6: B((0, 1.86, 0), (.27, .12, .27), HL)             # helmet
        else: B((0, 1.85, 0), (.25, .14, .25), HL)                                # beanie
        self.legs, self.arms = [], []
        for sx in (-.12, .12):
            piv = Entity(parent=self, position=(sx, .88, 0)); B((0, -.44, 0), (.19, .88, .22), PT, piv)
            B((0, -.84, .04), (.2, .1, .3), BT, piv); self.legs.append(piv)
        for sx in (-.3, .3):
            piv = Entity(parent=self, position=(sx, 1.45, 0)); B((0, -.3, 0), (.13, .6, .14), U, piv); self.arms.append(piv)
        B((.2, 1.2, .4), (.06, .1, .62), DARK)
        self.flash = B((.2, 1.22, .8), (.12, .12, .12), color.yellow); self.flash.enabled = False
        # performance: body combined into single mesh (animated pivots and muzzle flash excluded)
        pivots = self.legs + self.arms
        self.combine(ignore=[self.flash] + pivots + [c for p in pivots for c in p.children])
        for p in pivots: p.combine()

    def fwd(self):
        h = math.radians(self.rotation_y); return Vec3(math.sin(h), 0, math.cos(h))

    def can_see(self):
        eye = self.position + Vec3(0, 1.7 * BOT_S, 0); to = camera.world_position - eye; d = to.length()
        if d > 75: return False
        flat = Vec3(to.x, 0, to.z)
        if d > 10 and flat.length() > .01 and self.fwd().dot(flat.normalized()) < .05: return False
        return not raycast(eye, to.normalized(), distance=max(.1, d - .3), ignore=[player]).hit

    def face(self, p, rate):
        dx, dz = p.x - self.x, p.z - self.z
        if abs(dx) + abs(dz) < .01: return 0
        diff = (math.degrees(math.atan2(dx, dz)) - self.rotation_y + 180) % 360 - 180
        self.rotation_y += max(-rate * time.dt, min(rate * time.dt, diff)); return diff

    def follow(self, speed):
        if not self.path: return False
        tgt = self.path[0]
        if math.hypot(tgt.x - self.x, tgt.z - self.z) < .8: self.path.pop(0); return bool(self.path)
        if abs(self.face(tgt, 420)) < 50: self.position += self.fwd() * speed * time.dt
        return True

    def hear(self, pos):
        self.path = astar(w2c(self.x, self.z), w2c(pos.x, pos.z)) or []; self.state = 'investigate'

    def go(self, p, speed):
        if self.repath <= 0 or (not self.path and self.repath < .7):
            self.repath = 1.0; self.path = astar(w2c(self.x, self.z), w2c(p.x, p.z)) or []
        return self.follow(speed)

    def fire(self):
        self.flash.enabled = True; invoke(setattr, self.flash, 'enabled', False, delay=.05)
        d = (player.position - self.position).length(); play('bot_shot', (1 - d / 70) * .8)
        p = max(.1, min(.65, .8 - d / 55)) * (.75 if state['crouch'] else 1) * (.85 if any(held_keys[k] for k in 'wasd') else 1)
        p *= DIFFS[prof['diff']][2]  # difficulty: accuracy multiplier
        if random.random() < p: hurt_player(random.randint(6, 11))

    def take(self, dmg):
        if getattr(self, 'net', False): net_shoot(self, dmg); return
        self.hp -= dmg
        if self.hp <= 0: self.die(); return
        if self.state != 'combat':
            self.state, self.react, self.path = 'combat', .3, []; self.last_known = Vec3(player.x, 0, player.z)

    def die(self):
        self.dead = True; state['kills'] += 1; state['money'] += 300; self.flash.enabled = False; event('kill', state.pop('ctx', None) or {})
        state['streak'] += 1; state['best_streak'] = max(state['best_streak'], state['streak'])
        bonus = {3: (50, 'DOUBLE KILL!'), 5: (150, 'RAMPAGE!'), 8: (300, 'UNSTOPPABLE!'), 10: (500, 'GODLIKE!'),
                 15: (900, 'TANRI MODU!')}.get(state['streak'])
        if bonus:
            state['money'] += bonus[0]; flash_msg(f"{bonus[1]} +${bonus[0]}", 1.4); play('draw', .6)
        for l in self.legs: l.rotation_x = 0
        for a in self.arms: a.rotation_x = 0
        if self in bots: bots.remove(self)
        self.animate('rotation_x', random.choice([-90, 90]), duration=.5, curve=curve.out_quad); destroy(self, delay=4)
        if not bots:
            if state['wave_dmg'] == 0: event('clean', {})
            invoke(next_wave, delay=2)

    def update(self):
        if getattr(self, 'net', False): return
        if self.dead or state['dead'] or state['shop'] or state['menu']: return
        dt = time.dt; moving = False; self.repath -= dt; self.think -= dt
        if self.think <= 0:
            self.think = .1; self.sees = self.can_see()
            if self.sees:
                if self.state != 'combat':
                    self.state, self.react, self.path = 'combat', random.uniform(.12, .25), []
                    for o in bots:  # on spotting, alert nearby bots
                        if o is not self and not o.dead and o.state in ('patrol', 'search') and (o.position - self.position).length() < 45: o.hear(player.position)
                self.last_known = Vec3(player.x, 0, player.z)
            elif self.state == 'combat':
                self.state, self.search_t = 'search', 7
                self.path = astar(w2c(self.x, self.z), w2c(self.last_known.x, self.last_known.z)) or []
        if self.state == 'combat':
            d = (player.position - self.position).length(); diff = self.face(player.position, 260)
            if d > 12: moving = self.go(Vec3(player.x, 0, player.z), 5.2)
            else:
                self.strafe_t -= dt
                if self.strafe_t <= 0: self.strafe, self.strafe_t = random.choice([-1, 1]), random.uniform(.8, 2.2)
                f = self.fwd(); mv = Vec3(f.z, 0, -f.x) * self.strafe * 2.2 - (f * 2.2 if d < 7 else Vec3(0, 0, 0))
                if free(self.position + mv * dt * 4): self.position += mv * dt; moving = True
                else: self.strafe = -self.strafe
            self.react -= dt
            if self.react <= 0 and abs(diff) < 20 and self.sees:
                self.shoot_t -= dt
                if self.shoot_t <= 0:
                    self.fire(); self.burst += 1; self.shoot_t = .3
                    if self.burst >= 4: self.burst, self.shoot_t = 0, random.uniform(.6, 1.2)
        elif self.state == 'investigate':
            moving = self.follow(3.2)
            if not self.path: self.state, self.search_t = 'search', 4
        elif self.state == 'search':
            moving = self.follow(3.6)
            if not self.path: self.rotation_y += 70 * dt
            self.search_t -= dt
            if self.search_t <= 0: self.state, self.path = 'patrol', []
        else:
            if self.path: moving = self.follow(2.0)
            else:
                self.wait -= dt
                if self.wait <= 0:
                    self.path = astar(w2c(self.x, self.z), random_node()) or []; self.wait = random.uniform(1, 4)
        self.amp += ((1 if moving else 0) - self.amp) * min(1, dt * 8); self.phase += dt * 9
        sw = math.sin(self.phase) * 35 * self.amp
        self.legs[0].rotation_x, self.legs[1].rotation_x = sw, -sw
        if self.state == 'combat': self.arms[0].rotation_x, self.arms[1].rotation_x = -70, -80
        else: self.arms[0].rotation_x, self.arms[1].rotation_x = -sw * .6, sw * .6


def spawn_wave(n):
    n = min(MAX_BOTS, max(1, round(n * DIFFS[prof['diff']][1])))  # enemy count scaled to difficulty (capped on low-end hardware)
    for _ in range(n):
        for _ in range(30):
            i, j = random_node(); p = c2w(i, j)
            if (p - player.position).length() > 45: break
        bots.append(Bot(p))


def next_wave():
    if state['dead'] or state['menu']: return
    state['wave'] += 1; state['wave_dmg'] = 0; event('wave', {'n': state['wave']}); state['hp'] = min(100, state['hp'] + 25); state['money'] += 500
    flash_msg(f"Wave {state['wave']}", 1.5); spawn_wave(min(30, 5 + 3 * state['wave']))


def restart():
    global cur
    for b in bots[:]: destroy(b)
    bots.clear()
    state.update(hp=100, wave=1, dead=False, kills=0, reloading=False, money=5000, armor=0.0, scoped=0, streak=0)
    for k, w in W.items(): w['ammo'] = w['mag']; w['owned'] = k in ('pistol', 'knife')
    W[cur]['root'].enabled = False; cur = 'pistol'; W[cur]['root'].enabled = True
    player.position = (0, 2, -72); player.cv = Vec3(0, 0, 0); msg.text = ''; state['earn'] = 0; state['wave_dmg'] = 0; state['ctx'] = {}; player.camera_pivot.rotation_z = 0; spawn_wave(9)


# ================================================================ LAN (offline multiplayer)
# The host computer is authoritative: health, kills, respawning are on its side. Clients send their position,
# and report hits to the server. Remote players are drawn as Bot objects but their AI doesn't run.
NET = dict(on=False, host=False, id=None, mode='ffa', team=0, sock=None, srv=None, conns={},
           players={}, rows={}, bots={}, inbox=queue.Queue(), gen=0, last_bcast=0.0, last_send=0.0,
           over=None, over_t=0.0, feed=[])
LAN_PORT = 27015
LAN_MAX = 10
LAN_LIMIT = {'ffa': 15, 'team': 10}
LAN_MODE_TXT = {'ffa': 'Free For All', 'team': 'Team'}
LAN_RESPAWN = 3.0
LAN_ROUND_WAIT = 6.0
LAN_SEND_HZ = 15
LAN_STATE_HZ = 10
lan_banner = Text('', parent=camera.ui, origin=(0, 0), position=(0, .3), scale=2.2, color=color.yellow)


def net_status(t): net_status_txt.text = t


def net_name(): return (name_f.text or 'Player').strip()[:12] or 'Player'


def lan_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET): ips.add(info[4][0])
    except OSError:
        pass
    return ', '.join(sorted(ip for ip in ips if not ip.startswith('127.'))) or '127.0.0.1'


def _net_send(s, d):
    if s is None: return
    try: s.sendall((json.dumps(d) + '\n').encode())
    except OSError: pass


def _net_reader(s, tag, gen):
    buf = b''
    try:
        while True:
            data = s.recv(65536)
            if not data: break
            buf += data
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                if line: NET['inbox'].put((gen, tag, json.loads(line)))
    except (OSError, ValueError):
        pass
    NET['inbox'].put((gen, tag, {'t': '_gone'}))


def _net_accept(srv, gen):
    nid = 1
    while True:
        try: c, _ = srv.accept()
        except OSError: break
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        NET['conns'][nid] = c
        threading.Thread(target=_net_reader, args=(c, nid, gen), daemon=True).start()
        nid += 1


def lan_spawn():
    i, j = random_node(); p = c2w(i, j)
    return [p.x, 2.0, p.z]


def _lan_add(pid, name):
    team = 0
    if NET['mode'] == 'team':
        red = sum(1 for p in NET['players'].values() if p['team'] == 0)
        team = 0 if red <= len(NET['players']) - red else 1
    NET['players'][pid] = dict(name=name, team=team, hp=100, alive=True, kills=0, deaths=0,
                               pos=lan_spawn(), ry=0.0, respawn=0.0)


def make_rows():
    return {pid: [p['name'], p['pos'][0], p['pos'][1], p['pos'][2], p['ry'], p['alive'], p['kills'], p['deaths'], p['team'], p['hp']]
            for pid, p in NET['players'].items()}


def lan_begin(spawn):
    for b in bots[:]: destroy(b)
    bots.clear()
    state.update(menu=False, shop=False, inv=False, hp=100, dead=False, kills=0, reloading=False,
                 armor=0.0, scoped=0, streak=0, wave_dmg=0, ctx={})
    for k, w in W.items(): w['ammo'] = w['mag']
    player.position = Vec3(*spawn); player.cv = Vec3(0, 0, 0)
    player.camera_pivot.rotation_z = 0; msg.text = ''
    menu_ui.enabled = case_ui.enabled = missions_ui.enabled = False
    hud.enabled = True; player.enabled = True; mouse.locked = True; mouse.visible = False


def lan_host(m):
    if NET['on']: return
    try:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(('0.0.0.0', LAN_PORT)); srv.listen(16)
    except OSError as e:
        net_status(f'Could not open server (port {LAN_PORT} may be in use): {e}'); return
    NET['gen'] += 1
    NET.update(on=True, host=True, id=0, mode=m, srv=srv, players={}, rows={}, over=None, feed=[])
    threading.Thread(target=_net_accept, args=(srv, NET['gen']), daemon=True).start()
    _lan_add(0, net_name())
    NET['team'] = NET['players'][0]['team']
    lan_begin(NET['players'][0]['pos'])
    net_status('')


def lan_join(ip):
    if NET['on']: return
    if not ip: net_status('Bir IP adresi yaz'); return
    try: s = socket.create_connection((ip, LAN_PORT), timeout=4)
    except OSError:
        net_status(f'{ip}:{LAN_PORT} not found. Check IP, server, and firewall.'); return
    s.settimeout(None)
    NET['gen'] += 1
    NET.update(on=True, host=False, id=None, sock=s, players={}, rows={}, over=None, feed=[])
    threading.Thread(target=_net_reader, args=(s, 'srv', NET['gen']), daemon=True).start()
    _net_send(s, {'t': 'join', 'name': net_name()})
    net_status('Connected, waiting for game...')


def lan_close(text='', go=True):
    playing = not state['menu']
    if not NET['on']:
        if text: net_status(text)
        return
    NET['on'] = False
    for s in list(NET['conns'].values()) + [NET['sock'], NET['srv']]:
        if s is not None:
            try: s.close()
            except OSError: pass
    for b in list(NET['bots'].values()):
        if b in bots: bots.remove(b)
        destroy(b.name_t); destroy(b)
    NET.update(conns={}, sock=None, srv=None, host=False, id=None, players={}, rows={}, bots={}, over=None, feed=[])
    lan_banner.text = ''
    if text: net_status(text)
    if go and playing: go_menu()


def _lan_notify(pid, d):
    if pid == 0: lan_local(d)
    else: _net_send(NET['conns'].get(pid), d)


def broadcast_all(d):
    for s in list(NET['conns'].values()): _net_send(s, d)
    lan_local(d)


def broadcast_state():
    d = {'t': 'state', 'over': NET['over'], 'p': {str(k): v for k, v in NET['rows'].items()}}
    for s in list(NET['conns'].values()): _net_send(s, d)


def lan_local(d):
    """Events are processed identically on both the client and the host's own screen."""
    t = d.get('t')
    if t == 'hp':
        if d['hp'] < state['hp']: hurt.alpha = .35; play('hurt', .5)
        state['hp'] = d['hp']
    elif t == 'dead':
        state.update(hp=0, dead=True); set_scope(False); msg.text = 'YOU DIED - respawning'
    elif t == 'spawn':
        state.update(hp=100, dead=False); player.position = Vec3(*d['pos']); player.cv = Vec3(0, 0, 0); msg.text = ''
    elif t == 'kill':
        NET['feed'] = (NET['feed'] + [f"{d['k']}  >  {d['v']}"])[-5:]
        if d['by'] == NET['id']:
            state['money'] += 300; flash_msg('KILL +$300', 1)


def lan_damage(victim, dmg, shooter):
    P = NET['players']; v = P.get(victim); s = P.get(shooter)
    if NET['over'] or not v or not s or not v['alive']: return
    if victim != shooter and NET['mode'] == 'team' and v['team'] == s['team']: return
    v['hp'] -= int(round(dmg))
    if v['hp'] > 0:
        _lan_notify(victim, {'t': 'hp', 'hp': v['hp']}); return
    v.update(hp=0, alive=False, deaths=v['deaths'] + 1, respawn=pytime.time() + LAN_RESPAWN)
    if victim != shooter: s['kills'] += 1
    broadcast_all({'t': 'kill', 'k': s['name'], 'v': v['name'], 'by': shooter})
    _lan_notify(victim, {'t': 'dead'})
    lan_check_end()


def lan_check_end():
    if NET['over']: return
    lim = LAN_LIMIT[NET['mode']]
    if NET['mode'] == 'ffa':
        top = max(NET['players'].values(), key=lambda p: p['kills'])
        if top['kills'] >= lim: NET['over'] = f"{top['name']} wins!"
    else:
        tk = {0: 0, 1: 0}
        for p in NET['players'].values(): tk[p['team']] += p['kills']
        for t in (0, 1):
            if tk[t] >= lim: NET['over'] = ('Red' if t == 0 else 'Blue') + ' team wins!'
    if NET['over']: NET['over_t'] = pytime.time()


def lan_host_tick():
    now = pytime.time()
    if NET['over'] and now >= NET['over_t'] + LAN_ROUND_WAIT:
        NET['over'] = None
        for p in NET['players'].values(): p.update(kills=0, deaths=0, alive=False, respawn=now)
    for pid, p in list(NET['players'].items()):
        if not p['alive'] and not NET['over'] and now >= p['respawn']:
            p.update(alive=True, hp=100, pos=lan_spawn())
            _lan_notify(pid, {'t': 'spawn', 'pos': p['pos']})
    NET['rows'] = make_rows()
    sync_bots(NET['rows'])
    if now - NET['last_bcast'] >= 1 / LAN_STATE_HZ:
        NET['last_bcast'] = now; broadcast_state()


def lan_host_msg(tag, d):
    t = d.get('t'); P = NET['players']
    if t == 'join':
        if len(P) >= LAN_MAX: _net_send(NET['conns'].get(tag), {'t': 'full'}); return
        _lan_add(tag, str(d.get('name', 'Player'))[:12])
        _net_send(NET['conns'].get(tag), {'t': 'welcome', 'id': tag, 'mode': NET['mode'],
                                          'team': P[tag]['team'], 'pos': P[tag]['pos']})
    elif t == 'pos' and tag in P and P[tag]['alive']:
        P[tag]['pos'] = d['p']; P[tag]['ry'] = d.get('ry', 0.0)
    elif t == 'hit' and tag in P:
        lan_damage(int(d['victim']), float(d['dmg']), tag)
    elif t == '_gone' and tag in NET['conns']:
        s = NET['conns'].pop(tag)
        try: s.close()
        except OSError: pass
        P.pop(tag, None)


def lan_client_msg(d):
    t = d.get('t')
    if t == 'welcome':
        NET.update(id=d['id'], mode=d['mode'], team=d['team'])
        lan_begin(d['pos']); net_status('')
    elif t == 'state':
        if NET['id'] is None: return
        NET['over'] = d.get('over')
        sync_bots({int(k): v for k, v in d['p'].items()})
    elif t == 'full': lan_close('Server full (max 10 players)')
    elif t == '_gone': lan_close('Connection to server lost')
    else: lan_local(d)


def sync_bots(P):
    NET['rows'] = P; me = NET['id']
    for pid, r in P.items():
        if pid == me: continue
        name, x, y, z, ry, alive, kills, deaths, team, hp = r
        b = NET['bots'].get(pid)
        if b is None:
            b = Bot(Vec3(x, y, z)); b.net = True; b.pid = pid
            b.name_t = Text(name, billboard=True, origin=(0, 0), scale=9, color=color.white)
            bots.append(b); NET['bots'][pid] = b
        b.position = Vec3(x, y, z); b.rotation_y = ry; b.team = team
        b.team_skip = NET['mode'] == 'team' and NET['team'] == team
        b.dead = not alive; b.enabled = alive
        b.name_t.text = name; b.name_t.position = (x, y + 2.3, z); b.name_t.enabled = alive
    for pid in list(NET['bots']):
        if pid not in P or pid == me:
            b = NET['bots'].pop(pid)
            if b in bots: bots.remove(b)
            destroy(b.name_t); destroy(b)


def net_shoot(b, dmg):
    if b.dead or getattr(b, 'team_skip', False): return
    if NET['host']: lan_damage(b.pid, dmg, NET['id'])
    else: _net_send(NET['sock'], {'t': 'hit', 'victim': b.pid, 'dmg': dmg})


def lan_pump():
    while not NET['inbox'].empty():
        gen, tag, d = NET['inbox'].get_nowait()
        if gen != NET['gen'] or not NET['on']: continue
        if NET['host']: lan_host_msg(tag, d)
        elif tag == 'srv': lan_client_msg(d)


def lan_update():
    now = pytime.time()
    lan_banner.text = NET['over'] or ''
    if NET['host']:
        p = NET['players'].get(0)
        if p and p['alive'] and not state['menu']:
            p['pos'] = [player.x, player.y, player.z]; p['ry'] = player.rotation_y
        lan_host_tick()
    elif NET['sock'] is not None and not state['menu'] and not state['dead']:
        if now - NET['last_send'] >= 1 / LAN_SEND_HZ:
            NET['last_send'] = now
            _net_send(NET['sock'], {'t': 'pos', 'p': [player.x, player.y, player.z], 'ry': player.rotation_y})


def lan_hud():
    rows = NET['rows']; mine = rows.get(NET['id'])
    k, d = (mine[6], mine[7]) if mine else (0, 0)
    w = W[cur]
    ammo = '' if cur == 'knife' else f"Mermi {w['ammo']}/{w['mag']}"
    lines = [f"HP {state['hp']}  Armor {int(state['armor'])}  ${state['money']}   {ammo}",
             f"{w['label']} | Skin: {w['skins'][w['si']]['name']}",
             f"{LAN_MODE_TXT[NET['mode']]}   Kills {k}  Deaths {d}   Target {LAN_LIMIT[NET['mode']]}   Players {len(rows)}   [B] Shop"]
    if NET['host']: lines.append(f"Server IP: {lan_ips()}   (others connect to this IP)")
    if held_keys['tab']:
        for pid, r in sorted(rows.items(), key=lambda kv: -kv[1][6])[:10]:
            lines.append(f"  {r[0]:<12} K {r[6]}  D {r[7]}")
    return '\n'.join(lines + NET['feed'][-4:])


# ================================================================ INPUT & LOOP
SHOP_ITEMS = [('rifle', 'Rifle', 2700), ('awp', 'AWP', 4750), ('smg', 'SMG', 1250), ('shotgun', 'Shotgun', 1500),
              ('deagle', 'Deagle', 900), ('armor', 'Armor', 650), ('medkit', 'Health +50', 350), ('ammo', 'Refill ammo', 0)]
shop_ui = Entity(parent=camera.ui, z=-.3, enabled=False)
panel = Entity(parent=shop_ui, model='quad', scale=(.8, .78), color=color.black); panel.alpha = .88
Text('SHOP', parent=shop_ui, origin=(0, 0), position=(0, .32), scale=2, color=color.white)
money_txt = Text('', parent=shop_ui, origin=(0, 0), position=(0, .255), scale=1.4, color=color.lime)
Text('B or Esc: close', parent=shop_ui, origin=(0, 0), position=(0, -.35), scale=1, color=color.gray)
shop_btns = {}


def refresh_shop():
    money_txt.text = f"Money: ${state['money']}"
    for key, label, price in SHOP_ITEMS:
        owned = key in W and W[key]['owned']; b = shop_btns[key]
        b.text = f"{label}  " + ('(free)' if price == 0 else f'${price}') + ('  [OWNED]' if owned else '')
        b.color = color.green if (not owned and state['money'] >= price) else color.dark_gray


def buy(key):
    price = {k: p for k, _, p in SHOP_ITEMS}[key]
    if key in W and W[key]['owned']: return
    if state['money'] < price: flash_msg('Not enough money', .8); return
    state['money'] -= price
    if key in W: W[key]['owned'] = True; W[key]['ammo'] = W[key]['mag']; toggle_shop(False); select(key); return
    if key == 'armor': state['armor'] = 100.0
    elif key == 'medkit': state['hp'] = min(100, state['hp'] + 50)
    elif key == 'ammo':
        for w in W.values(): w['ammo'] = w['mag']
    refresh_shop()


for i, (key, label, price) in enumerate(SHOP_ITEMS):
    shop_btns[key] = Button(parent=shop_ui, text='', scale=(.37, .075), position=(-.2 + .4 * (i % 2), .17 - (i // 2) * .1),
                            on_click=(lambda k=key: buy(k)))


def toggle_shop(v):
    state['shop'] = v; shop_ui.enabled = v; mouse.locked = not v; mouse.visible = v
    if v: set_scope(0); refresh_shop()


ORDER = ['rifle', 'awp', 'pistol', 'knife', 'smg', 'shotgun', 'deagle']
KEYS = {'1': 'rifle', '2': 'pistol', '3': 'knife', '4': 'awp', '5': 'smg', '6': 'shotgun', '7': 'deagle'}

# ================================================================ INVENTORY (I key)
inv_ui = Entity(parent=camera.ui, z=-.35, enabled=False)
inv_bg = Entity(parent=inv_ui, model='quad', scale=(.9, .8), color=color.black); inv_bg.alpha = .9
Text('INVENTORY', parent=inv_ui, origin=(0, 0), position=(0, .36), scale=2, color=color.white)
inv_stats = Text('', parent=inv_ui, origin=(0, 0), position=(0, .27), scale=1.1, color=color.lime)
SLOT_OF = {v: k for k, v in KEYS.items()}
inv_rows = {k: Text('', parent=inv_ui, origin=(-.5, 0), position=(-.42, .15 - i * .068), scale=1.05, color=color.white)
            for i, k in enumerate(ORDER)}
inv_detail = Text('', parent=inv_ui, origin=(-.5, 1), position=(.0, .2), scale=1.0, color=color.white)
inv_cross = Text('', parent=inv_ui, origin=(-.5, 0), position=(-.42, -.33), scale=1.05, color=color.azure)
Text('1-4: select weapon   C: crosshair style   V: crosshair color   I or Esc: close', parent=inv_ui, origin=(0, 0),
     position=(0, -.4), scale=.9, color=color.gray)


def weapon_stats(k):
    w = W[k]
    if k == 'knife':
        return f"Damage: slash 35 · stab 60 (backstab 100)\nRange: close (2.4 - 2.6 m)\nSpeed: run x{KNIFE_RUN:.2f}"
    per_sec = 1 / w['rate']
    acc = max(0, 100 - w['spread'] * 1000)
    return (f"Damage: {w['dmg']} (headshot x6)\nFire rate: {per_sec:.1f} / sec   {'automatic' if w['auto'] else 'semi-auto'}\n"
            f"Magazine: {w['mag']} rounds\nAccuracy (standing): {acc:.0f}%   Recoil: {w['kick']:.1f}\n"
            f"Wallbang damage: {int(WALL_DMG * 100)}%" + (f"\nPellets: {w['pellets']} (each deals {w['dmg']} damage)" if w.get('pellets') else ''))


def refresh_inv():
    inv_stats.text = f"HP {state['hp']}   Armor {int(state['armor'])}   ${state['money']}   Credits {prof['credits']}"
    for k in ORDER:
        w = W[k]; mark = '>' if k == cur else ' '
        own = 'OWNED' if w['owned'] else 'NONE'
        ammo = '' if k == 'knife' else f"  {w['ammo']}/{w['mag']}"
        inv_rows[k].text = f"{mark} [{SLOT_OF[k]}] {w['label']:<8} {own:<5}{ammo}"
        inv_rows[k].color = color.lime if k == cur else (color.white if w['owned'] else color.gray)
    w = W[cur]
    inv_detail.text = (f"{w['label']}  ·  Skin: {w['skins'][w['si']]['name']}\n\n{WDESC[cur]}\n\n{weapon_stats(cur)}")
    cfg = prof.get('cross', [0, 0])
    inv_cross.text = f"Crosshair: {CROSS_STYLES[cfg[0]][0]}  ·  Color: {CROSS_COLORS[cfg[1]][0]}"


def cycle_cross(idx):
    cfg = prof.setdefault('cross', [0, 0]); n = (len(CROSS_STYLES), len(CROSS_COLORS))[idx]
    cfg[idx] = (cfg[idx] + 1) % n; save_prof(); refresh_inv()


def toggle_inv(v):
    if v and (state['dead'] or state['menu'] or state['shop']): return
    state['inv'] = v; inv_ui.enabled = v; mouse.locked = not v; mouse.visible = v
    if v: refresh_inv()


def cycle_weapon(step):
    i = ORDER.index(cur)
    for _ in range(len(ORDER)):
        i = (i + step) % len(ORDER)
        if W[ORDER[i]]['owned']: select(ORDER[i]); return


def input(key):
    if state['menu']: return
    if state.get('inv'):
        if key in ('i', 'escape'): toggle_inv(False)
        elif key in KEYS: select(KEYS[key]); refresh_inv()
        elif key == 'c': cycle_cross(0)
        elif key == 'v': cycle_cross(1)
        return
    if state['shop']:
        if key in ('b', 'escape'): toggle_shop(False)
        return
    if key == 'escape': go_menu(); return
    if state['dead']:
        if key == 'r' and not NET['on']: restart()
        return
    if key == 'b': toggle_shop(True)
    elif key == 'i': toggle_inv(True)
    elif key in KEYS: select(KEYS[key])
    elif key in ('scroll up', 'scroll down'): cycle_weapon(1 if key == 'scroll down' else -1)
    elif key == 'r': start_reload()
    elif key == 'e':
        own = prof['owned'][cur]; j = own.index(W[cur]['si']) if W[cur]['si'] in own else 0
        W[cur]['si'] = own[(j + 1) % len(own)]; prof['equip'][cur] = W[cur]['si']; apply_skin(cur)
    elif key == 'y' and cur == 'knife': state['kspin'] = not state['kspin']  # toggle knife spinner
    elif key == 'f' and not anim['name'] and not state['reloading']: start_anim('inspect', 2.2); play('swing' if cur == 'knife' else 'draw', .4)
    elif key == 'left mouse down':
        state['kspin'] = False
        if cur == 'knife': melee('slash')
        elif not W[cur]['auto']: fire_gun()
    elif key == 'right mouse down':
        state['kspin'] = False
        if cur == 'knife': melee('stab')
        elif not state['reloading'] and anim['name'] != 'draw': cycle_scope()


def update():
    dt = time.dt; state['t'] += dt
    if cs['active']: case_tick(dt)
    update_radar()
    if NET['on']:
        lan_pump(); lan_update()
    if state['menu']:
        player.speed = 0; player.mouse_sensitivity = Vec2(0, 0); vm.enabled = scope_img.enabled = scope_dot.enabled = awp_img.enabled = awp_dot.enabled = False
        for c in crosshair: c.enabled = False
        return
    if state['shop'] or state.get('inv'):
        player.speed = 0; player.mouse_sensitivity = Vec2(0, 0)
        if state.get('inv'): refresh_inv()
        return
    shift = held_keys['left shift'] or held_keys['shift']; ctrl = held_keys['left control'] or held_keys['control']
    mv = any(held_keys[k] for k in 'wasd')
    state['crouch'], state['quiet'] = bool(ctrl), bool(shift or ctrl)
    dead = state['dead']; player.jump_height = 0 if dead else 2
    player.speed = 0 if dead else (2.6 if ctrl else (3.6 if shift else 7)) * ((.6 if cur == 'awp' else .85) if state['scoped'] else 1) * (KNIFE_RUN if cur == 'knife' and not state['scoped'] else 1)
    zl = {'rifle': [95, 55], 'pistol': [95, 78], 'awp': [95, 40, 15], 'knife': [95], 'smg': [95, 60]}.get(cur, [95]); tf = zl[min(state['scoped'], len(zl) - 1)]
    camera.fov += (tf - camera.fov) * min(1, dt * 14); k = camera.fov / 95; player.mouse_sensitivity = Vec2(0, 0) if dead else Vec2(40 * k, 40 * k)
    if abs(window.aspect_ratio - awp_img.scale_x) > .01:  # re-align scope background on fullscreen change
        awp_img.texture = _awp_texture(window.aspect_ratio); awp_img.scale = (window.aspect_ratio, 1)
    awp_ov = state['scoped'] > 0 and not dead and cur == 'awp' and camera.fov < 55
    rifle_ov = state['scoped'] > 0 and not dead and cur == 'rifle' and camera.fov < 66
    smg_ov = state['scoped'] > 0 and not dead and cur == 'smg' and camera.fov < 75      # SMG: red dot sight
    ov = awp_ov or rifle_ov or smg_ov
    scope_img.enabled = rifle_ov; scope_dot.enabled = rifle_ov or smg_ov; awp_img.enabled = awp_dot.enabled = awp_ov
    vm.enabled = not awp_ov and not dead  # on rifle the weapon stays visible under the scope
    cfg = prof.get('cross', [0, 0]); ck = CROSS_STYLES[cfg[0]][1]; cc_col = CROSS_COLORS[cfg[1]][1]
    for c in crosshair: c.enabled = (not ov) and ck in ('lines', 'both'); c.color = cc_col
    crosshair_dot.enabled = (not ov) and ck in ('dot', 'both'); crosshair_dot.color = cc_col
    player.camera_pivot.y += ((.4 if dead else (1.1 if ctrl else 2.0)) - player.camera_pivot.y) * min(1, dt * 12)
    player.camera_pivot.rotation_z += ((60 if dead else 0) - player.camera_pivot.rotation_z) * min(1, dt * 4)
    # Footstep: only when grounded, actually moving (speed > threshold), and after covering a certain distance
    hs_now = player.hspeed() if hasattr(player, 'hspeed') else 0
    walking = mv and hs_now > 1.5 and not state['quiet'] and getattr(player, 'grounded', True) and not state['dead']
    if walking:
        if not state.get('step_on'):          # first step plays immediately when walking starts
            state['step_on'] = True; state['step_d'] = 1.9
        state['step_d'] = state.get('step_d', 0) + hs_now * dt
        if state['step_d'] >= 1.9:            # one step every ~1.9 m
            state['step_d'] = 0; play('step', .35 * min(1, hs_now / 7)); make_noise(player.position, 24)
    elif state.get('step_on'):                # all footstep sounds stop immediately when walking ends
        state['step_on'] = False; state['step_d'] = 0
        for snd in SFX['step'][:-1]: snd.stop()
    rec = state['recoil'] * min(1, dt * 7); player.camera_pivot.rotation_x += rec; state['recoil'] -= rec  # aim settles back
    state['cool'] = max(0, state['cool'] - dt); hurt.alpha = max(0, hurt.alpha - dt * 1.2)
    if not state['dead'] and held_keys['left mouse'] and W[cur].get('auto'): fire_gun()
    if anim['name']:
        anim['t'] += dt
        if anim['cb'] and anim['t'] >= anim['cb_t']: cb = anim['cb']; anim['cb'] = None; cb()
        if anim['t'] >= anim['dur']: anim['name'] = None
    p, r = pose()
    if cur == 'rifle' and state['scoped'] and not dead:  # rifle aimed: barrel tip under scope, synced to vm
        k = min(1, max(0, (95 - camera.fov) / 40)); p = p + (Vec3(0.02, -0.15, 0.42) - p) * k; r = r + (Vec3(0, 0, 0) - r) * k
    if cur == 'knife':  # Y: knife spins in finger ring like a spinner
        if state['kspin'] and not dead: state['kspd'] = min(960, state['kspd'] + dt * 800)
        else:
            state['kspd'] = max(0, state['kspd'] - dt * 500)
            if state['kspd'] == 0: state['kang'] += (round(state['kang'] / 360) * 360 - state['kang']) * min(1, dt * 6)  # settle back to normal hold
        state['kang'] = (state['kang'] + state['kspd'] * dt) % 360
        state['tink_t'] -= dt
        if state['kspd'] > 200 and state['tink_t'] <= 0:  # dark purple/black trail (along blade arc) + metallic ring
            state['tink_t'] = .05; play('tink', .25)
            for th in (62, 80, 98):  # 3 points along blade arc: short trail strip
                a = math.radians(th); u = Vec3(0, math.cos(a), math.sin(a)); C = Vec3(0, -.2, 0) + Vec3(0, 0, .075)
                e = Entity(parent=KN, model='cube', position=C + u * .19, scale=.016, color=color.hex('#2a0a3a'))
                e.world_parent = vm; e.animate_scale(.002, duration=.3); destroy(e, delay=.35)
    if mv and not state['quiet']: p.y += math.sin(state['t'] * 9) * .008
    vm.position = p + Vec3(0, 0, -state['kick']); state['kick'] = max(0, state['kick'] - dt * 4); vm.rotation = r; KN.rotation = Vec3(KN_TILT, 0, 0) + kn_spin + Vec3(state['kang'], 0, 0); KN.position = kn_off
    spread = 0 if state['crouch'] else (.012 if mv and not state['quiet'] else .005)
    for i, c in enumerate(crosshair):
        c.x = (-1 if i == 0 else 1 if i == 1 else 0) * (.012 + spread); c.y = (1 if i == 2 else -1 if i == 3 else 0) * (.012 + spread)
    if player.y < -10: player.position = (0, 2, -72)
    w = W[cur]; ammo = '' if cur == 'knife' else f"Ammo {w['ammo']}/{w['mag']}" + ('  (reloading)' if state['reloading'] else '') + ('  (bolt...)' if cur == 'awp' and state['cool'] > 0 else '')
    st = ('CROUCHING' if ctrl else ('SILENT' if shift else 'RUNNING')) + (' · SCOPED' if state['scoped'] else '')
    streak_txt = f"   Streak {state['streak']}" if state['streak'] >= 2 else ''
    hud_txt = (f"HP {state['hp']}  Armor {int(state['armor'])}  ${state['money']}   {ammo}\n{w['label']} | Skin: {w['skins'][w['si']]['name']}   [{st}]\n"
                f"Wave {state['wave']}   Kills {state['kills']}   Bots left {len(bots)}{streak_txt}   [B] Shop  [I] Inventory")
    set_text(hud, lan_hud() if NET['on'] else hud_txt)


# ================================================================ PROFILE, MAIN MENU, CASE
import json, atexit
from datetime import date
KIND = lambda e: e['t'] == 'kill'
MISSIONS = {  # id: (description, goal, reward, counter function)
    'head5': ('Headshot 5 enemies', 5, 150, lambda e: KIND(e) and e.get('head')),
    'knife3': ('Kill 3 enemies with the karambit', 3, 200, lambda e: KIND(e) and e.get('weapon') == 'knife'),
    'back2': ('Get 2 backstab kills', 2, 250, lambda e: KIND(e) and e.get('back')),
    'awp5': ('Kill 5 enemies with the AWP', 5, 200, lambda e: KIND(e) and e.get('weapon') == 'awp'),
    'noscope2': ('No-scope 2 enemies with the AWP', 2, 350, lambda e: KIND(e) and e.get('weapon') == 'awp' and not e.get('scoped')),
    'pistol8': ('Kill 8 enemies with the pistol', 8, 150, lambda e: KIND(e) and e.get('weapon') == 'pistol'),
    'rifle15': ('Kill 15 enemies with the rifle', 15, 200, lambda e: KIND(e) and e.get('weapon') == 'rifle'),
    'quiet5': ('Kill 5 enemies while silent walking/crouching', 5, 200, lambda e: KIND(e) and e.get('quiet')),
    'far3': ('Kill 3 enemies from over 60 metres away', 3, 250, lambda e: KIND(e) and e.get('dist', 0) > 60),
    'wave5': ('Reach wave 5', 1, 300, lambda e: e['t'] == 'wave' and e['n'] >= 5),
    'smg10': ('Kill 10 enemies with the SMG', 10, 200, lambda e: KIND(e) and e.get('weapon') == 'smg'),
    'shot3': ('Kill 3 enemies with the shotgun', 3, 250, lambda e: KIND(e) and e.get('weapon') == 'shotgun'),
    'clean1': ('Complete a wave without taking damage', 1, 300, lambda e: e['t'] == 'clean'),
    'streak8': ('Achieve a kill streak of 8 in one run', 1, 350, lambda e: e['t'] == 'kill' and state['streak'] >= 8),
    'deagle10': ('Kill 10 enemies with the Deagle', 10, 250, lambda e: KIND(e) and e.get('weapon') == 'deagle'),
}
try: DATA_DIR = Path.home() / '.counter_clone'; DATA_DIR.mkdir(exist_ok=True)
except OSError: DATA_DIR = Path(__file__).resolve().parent
SAVE = DATA_DIR / 'save.json'; _OLD = Path(__file__).resolve().parent / 'cc_save.json'
if not SAVE.exists() and _OLD.exists():
    try: SAVE.write_text(_OLD.read_text(encoding='utf-8'), encoding='utf-8')
    except OSError: pass
FREE_CASES = 2   # free case opens per day
prof = dict(credits=1500, owned={k: [0] for k in W}, equip={}, missions={}, diff=1, free=dict(date='', left=FREE_CASES))
try:
    _d = json.loads(SAVE.read_text(encoding='utf-8'))
    prof['diff'] = int(_d.get('diff', 1)) % 4
    prof['cross'] = [int(x) % n for x, n in zip(_d.get('cross', [0, 0]), (len(CROSS_STYLES), len(CROSS_COLORS)))]
    prof['missions'] = {k: int(v) for k, v in _d.get('missions', {}).items() if k in MISSIONS}
    prof['credits'] = int(_d.get('credits', 1500))
    prof['free'] = dict(date=str(_d.get('free', {}).get('date', '')), left=int(_d.get('free', {}).get('left', FREE_CASES)))
    for k in W: prof['owned'][k] = sorted(set([0] + [int(i) for i in _d.get('owned', {}).get(k, []) if int(i) < len(W[k]['skins'])]))
    prof['equip'] = {k: int(v) for k, v in _d.get('equip', {}).items() if k in W}
except Exception:
    pass
for k in W:
    if prof['equip'].get(k, 0) in prof['owned'][k]: W[k]['si'] = prof['equip'].get(k, 0)
    apply_skin(k)


def save_prof():
    try:
        tmp = SAVE.with_suffix('.tmp'); tmp.write_text(json.dumps(prof), encoding='utf-8'); tmp.replace(SAVE)
    except OSError:
        pass


atexit.register(save_prof)


def fill_missions():
    while len(prof['missions']) < 3:
        prof['missions'][random.choice([m for m in MISSIONS if m not in prof['missions']])] = 0


def event(t, info):
    e = dict(t=t, weapon=None, head=False, back=False, dist=0, quiet=False, scoped=0); e.update(info)
    for mid in list(prof['missions']):
        title, goal, reward, fn = MISSIONS[mid]
        try: add = int(fn(e) or 0)
        except Exception: add = 0
        if not add: continue
        prof['missions'][mid] += add
        if prof['missions'][mid] >= goal:
            del prof['missions'][mid]; prof['credits'] += reward; fill_missions(); flash_msg(f'MISSION COMPLETE: +{reward} credits', 2.0); play('draw', .6)
    save_prof()


def bank():
    prof['credits'] += state['earn']; state['earn'] = 0; save_prof()


RARITY = {'blue': ('Mil-Spec', '#4b69ff', 60), 'purple': ('Restricted', '#8847ff', 25), 'pink': ('Classified', '#d32ce6', 10),
          'red': ('Covert', '#eb4b4b', 4), 'gold': ('Legendary ★', '#ffd700', 1)}
SKIN_R = {'Red Web': 'purple', 'Blue Steel': 'blue', 'Gold Plated': 'gold', 'Neon Green': 'pink', 'Night Camo': 'blue',
          'Ocean': 'blue', 'Blood Red': 'purple', 'Gold': 'gold', 'Purple Night': 'pink', 'Forest': 'blue', 'Ice': 'purple',
          'Red Dragon': 'red', 'Fade': 'pink', 'Doppler': 'purple', 'Tiger Tooth': 'red', 'Crimson Web': 'red'}
SKIN_R.update({
    'Hex Wave': 'blue', 'Lava Crack': 'red', 'Galaxy': 'pink', 'Carbon': 'blue',
    'Krom': 'purple', 'Devre': 'pink', 'Glitch': 'pink', 'Copper': 'purple',
    'Marble King': 'gold', 'Blood Lava': 'red', 'Night Galaxy': 'pink', 'Polar Chrome': 'purple',
    'Cosmic': 'gold', 'Hex Steel': 'blue', 'Marble': 'pink',
    'Pink Pop': 'pink', 'Desert Camo': 'blue', 'Blue Neon': 'blue', 'Urban': 'purple', 'Wave Gold': 'gold',
    'Oak': 'blue', 'Red Stripe': 'purple', 'Hex Gray': 'blue', 'Gold Fire': 'gold',
    'Black Chrome': 'purple', 'Space': 'pink', 'Magma': 'red', 'Gold Spark': 'gold', 'Hex Blue': 'blue',
})
POOL = [(k, i) for k in W for i in range(1, len(W[k]['skins']))]
CASE_PRICE = 500


def rar(k, i): return SKIN_R.get(W[k]['skins'][i]['name'], 'blue')


def roll():
    r = random.choices(list(RARITY), weights=[v[2] for v in RARITY.values()])[0]
    return random.choice([p for p in POOL if rar(*p) == r])


menu_ui = Entity(parent=camera.ui, z=-.4, enabled=False)
Entity(parent=menu_ui, model='quad', scale=(3, 1.2), color=color.black).alpha = .8
Text('COUNTER-LAN', parent=menu_ui, origin=(0, 0), position=(0, .3), scale=3.2, color=color.orange)
menu_cred = Text('', parent=menu_ui, origin=(0, 0), position=(0, .2), scale=1.5, color=color.lime)
Button(parent=menu_ui, text='PLAY', scale=(.4, .09), position=(0, .09), color=color.green, on_click=lambda: start_game())
Button(parent=menu_ui, text='MISSIONS', scale=(.4, .09), position=(0, -.02), color=color.azure, on_click=lambda: show_missions())
Button(parent=menu_ui, text=f'OPEN CASE (${CASE_PRICE} credits)', scale=(.4, .09), position=(0, -.13), color=color.orange, on_click=lambda: show_case())
Button(parent=menu_ui, text='QUIT', scale=(.4, .09), position=(0, -.24), color=color.red, on_click=lambda: application.quit())
Text('Complete missions, earn credits, open cases - E to cycle skins', parent=menu_ui, origin=(0, 0), position=(0, -.44), scale=1, color=color.gray)
# (name, enemy count multiplier, accuracy multiplier)
DIFFS = [('Easy', .6, .8), ('Normal', 1.0, 1.0), ('Hard', 1.7, 1.25), ('Nightmare', 2.4, 1.5)]


def cycle_diff():
    prof['diff'] = (prof['diff'] + 1) % len(DIFFS); diff_btn.text = f"DIFFICULTY: {DIFFS[prof['diff']][0]}"; save_prof()


diff_btn = Button(parent=menu_ui, text=f"DIFFICULTY: {DIFFS[prof['diff']][0]}", scale=(.4, .08), position=(0, -.35), color=color.violet, on_click=cycle_diff)

# LAN menu block (right side)
Text('LAN - offline multiplayer', parent=menu_ui, origin=(0, 0), position=(.36, .26), scale=1.1, color=color.lime)
Text('Your name:', parent=menu_ui, origin=(0, 0), position=(.36, .205), scale=1)
name_f = InputField(default_value='Player', parent=menu_ui, position=(.36, .175), scale=(.32, .05))
Text("Server IP (shown on the host's screen):", parent=menu_ui, origin=(0, 0), position=(.36, .12), scale=.8)
ip_f = InputField(default_value='192.168.1.', parent=menu_ui, position=(.36, .09), scale=(.32, .05))
Button(parent=menu_ui, text='HOST - Free For All', scale=(.32, .065), position=(.36, .0), color=color.green, on_click=lambda: lan_host('ffa'))
Button(parent=menu_ui, text='HOST - Team', scale=(.32, .065), position=(.36, -.08), color=color.azure, on_click=lambda: lan_host('team'))
Button(parent=menu_ui, text='CONNECT TO IP', scale=(.32, .065), position=(.36, -.16), color=color.violet, on_click=lambda: lan_join(ip_f.text.strip()))
net_status_txt = Text('', parent=menu_ui, origin=(0, 0), position=(.36, -.24), scale=.9, color=color.yellow)
missions_ui = Entity(parent=camera.ui, z=-.45, enabled=False)
Entity(parent=missions_ui, model='quad', scale=(3, 1.2), color=color.black).alpha = .92
Text('MISSIONS', parent=missions_ui, origin=(0, 0), position=(0, .36), scale=2.5, color=color.azure)
mission_rows = [Text('', parent=missions_ui, origin=(0, 0), position=(0, .2 - i * .14), scale=1.5, color=color.white) for i in range(3)]
Text('Credits are added automatically when a mission is completed and a new one is assigned', parent=missions_ui, origin=(0, 0), position=(0, -.17), scale=1, color=color.gray)
Button(parent=missions_ui, text='BACK', scale=(.4, .08), position=(0, -.3), color=color.gray, on_click=lambda: back_missions())


def refresh_missions():
    fill_missions()
    for row, mid in zip(mission_rows, list(prof['missions'])[:3]):
        t, goal, reward, _ = MISSIONS[mid]; row.text = f"{t}   [{prof['missions'][mid]}/{goal}]   +{reward} credits"


def show_missions():
    menu_ui.enabled = False; missions_ui.enabled = True; refresh_missions()


def back_missions():
    missions_ui.enabled = False; menu_ui.enabled = True; refresh_menu()

case_ui = Entity(parent=camera.ui, z=-.45, enabled=False)
Entity(parent=case_ui, model='quad', scale=(3, 1.2), color=color.black).alpha = .92
Text('OPENING CASE', parent=case_ui, origin=(0, 0), position=(0, .38), scale=2.2, color=color.orange)
case_cred = Text('', parent=case_ui, origin=(0, 0), position=(0, .31), scale=1.3, color=color.lime)
result_txt = Text('', parent=case_ui, origin=(0, 0), position=(0, -.2), scale=1.8, color=color.white)
Entity(parent=case_ui, model='quad', scale=(.006, .3), color=color.yellow, z=-.2, y=.02)   # center marker
case_open_btn = Button(parent=case_ui, text=f'OPEN CASE (${CASE_PRICE})', scale=(.27, .08), position=(-.3, -.35), color=color.orange, on_click=lambda: open_case())
free_btn = Button(parent=case_ui, text='OPEN FREE', scale=(.27, .08), position=(0, -.35), color=color.green, on_click=lambda: open_case(True))
case_back_btn = Button(parent=case_ui, text='BACK', scale=(.27, .08), position=(.3, -.35), color=color.gray, on_click=lambda: back_case())
cs = dict(active=False, t=0.0, dur=6.0, x0=0.0, x1=0.0, win=None, last=-1, strip=None, cards=[])
CW = .21


def refresh_menu():
    menu_cred.text = f"Credits: {prof['credits']}   |   Skins: {sum(len(v) - 1 for v in prof['owned'].values())}/{len(POOL)}"
    case_cred.text = f"Credits: {prof['credits']}"
    free_btn.text = f"OPEN FREE ({free_left()}/{FREE_CASES})"


def show_case():
    menu_ui.enabled = False; case_ui.enabled = True; result_txt.text = ''; refresh_menu()


def back_case():
    if cs['active']: return
    case_ui.enabled = False; menu_ui.enabled = True; refresh_menu()


def free_left():  # FREE_CASES free opens per day; resets automatically when the date changes
    today = date.today().isoformat()
    if prof['free'].get('date') != today:
        prof['free'] = dict(date=today, left=FREE_CASES); save_prof()
    return prof['free']['left']


def open_case(free=False):
    if cs['active']: return
    if free:
        if free_left() <= 0: result_txt.text = 'No free cases left today'; result_txt.color = color.red; return
        prof['free']['left'] -= 1
    else:
        if prof['credits'] < CASE_PRICE: result_txt.text = 'Not enough credits'; result_txt.color = color.red; return
        prof['credits'] -= CASE_PRICE
    save_prof(); refresh_menu(); result_txt.text = ''
    if cs['strip']: destroy(cs['strip'])
    wi = 38; items = [roll() for _ in range(46)]; win = roll(); items[wi] = win
    strip = Entity(parent=case_ui, y=.02, z=-.1); cs['cards'] = []
    for i, (k, si) in enumerate(items):
        name, col = W[k]['skins'][si]['name'], color.hex(RARITY[rar(k, si)][1])
        q = Entity(parent=strip, model='quad', x=i * CW, scale=(CW - .012, .26), color=col.tint(-.55))
        b = Entity(parent=strip, model='quad', x=i * CW, y=-.12, scale=(CW - .012, .014), color=col, z=-.01)
        t1 = Text(name, parent=strip, origin=(0, 0), x=i * CW, y=.02, z=-.02, scale=.7, color=color.white)
        t2 = Text(W[k]['label'], parent=strip, origin=(0, 0), x=i * CW, y=-.04, z=-.02, scale=.6, color=color.light_gray)
        cs['cards'] += [(i * CW, q), (i * CW, b), (i * CW, t1), (i * CW, t2)]
    cs.update(active=True, t=0.0, dur=6.0, x0=0.0, x1=-wi * CW + random.uniform(-.07, .07), win=win, last=-1, strip=strip)
    case_open_btn.color = color.dark_gray


def case_tick(dt):
    cs['t'] += dt; p = min(1, cs['t'] / cs['dur']); e = 1 - (1 - p) ** 4
    st = cs['strip']; st.x = cs['x0'] + (cs['x1'] - cs['x0']) * e
    idx = int(round(-st.x / CW))
    if idx != cs['last']: cs['last'] = idx; play('tick', .3)
    for x, ent in cs['cards']: ent.enabled = abs(st.x + x) < .62
    if p >= 1:
        cs['active'] = False; k, si = cs['win']; name = W[k]['skins'][si]['name']; r = RARITY[rar(k, si)]
        if si in prof['owned'][k]:
            prof['credits'] += 100; extra = '  (duplicate: +100 credits)'
        else:
            prof['owned'][k].append(si); prof['owned'][k].sort(); extra = '  NEW!'
        prof['equip'][k] = si; W[k]['si'] = si; apply_skin(k); save_prof(); refresh_menu()
        result_txt.text = f"{W[k]['label']} | {name}  [{r[0]}]{extra}"; result_txt.color = color.hex(r[1]); play('draw', .6)
        case_open_btn.color = color.orange


def start_game():
    if cs['active']: return
    menu_ui.enabled = case_ui.enabled = missions_ui.enabled = False; state['menu'] = False; hud.enabled = True
    mouse.locked = True; mouse.visible = False; restart()


def go_menu():
    lan_close(go=False)
    bank()
    for b in bots[:]: destroy(b)
    bots.clear()
    state.update(menu=True, shop=False, scoped=0, dead=False); shop_ui.enabled = False; hud.enabled = False; msg.text = ''
    player.camera_pivot.rotation_z = 0
    menu_ui.enabled = True; case_ui.enabled = missions_ui.enabled = False; refresh_menu(); mouse.locked = False; mouse.visible = True


state.update(menu=True, earn=0, wave_dmg=0, ctx={}, kspin=False, kspd=0.0, kang=0.0, tink_t=0.0, inv=False)
fill_missions(); save_prof()
go_menu()
if TEST:
    start_game()
    for _ in range(90): app.step()
    print('smoke ok, bots:', len(bots), 'free cells:', sum(not c for r in blocked for c in r))
else:
    app.run()
