# Counter-Clone 2 & Counter-Lan

A 3D Counter-Strike style FPS game built with Python and **Ursina Engine**, supporting single-player bot wave defense and offline local-network (LAN) multiplayer.

## What I Built and Why
I wanted to build a fast-paced 3D tactical shooter from scratch in Python without relying on heavy external game editors, combining single-player bot waves with local-network multiplayer so friends on the same network can play together. Building it also let me experiment directly with movement physics, bot pathfinding, weapon/skin systems, and procedural/custom sound effects.

## Problem Solved
- Prototyping and customizing 3D FPS mechanics (movement feel, weapons, skins, radar, and AI bots) in pure Python without heavy commercial engine overhead.
- Enabling local multiplayer sessions over a LAN without requiring external game servers.
- Organizing single-player wave survival and multiplayer modes cleanly alongside audio assets (`cc_sounds/`).

## Tools & Technologies Used
- **Python:** Core game logic, networking/state handling, UI/menus, and save data structure.
- **Ursina Engine:** 3D rendering, scene entities, camera/input handling, and game loop.
- **Custom & Procedural Audio (`cc_sounds/`):** Sound effects for movement, weapons, reloads, impacts, and ambient cues.

## Installation & Usage
1. Clone the repository and enter the folder:
   git clone https://github.com/YusifMurad/counter-strike.git
   cd counter-strike
2. Install dependencies:
   pip install -r requirements.txt
3. Run a mode:
   - Single-Player (bots): `python3 Counter_Single_Player.py`
   - LAN Multiplayer: `python3 Counter_Multiple.py`

## Controls
- **WASD:** Move | **Space:** Jump | **Shift:** Walk quietly | **Ctrl:** Crouch
- **Left Click:** Shoot / Karambit slash | **Right Click:** Aim / Scope / Karambit stab
- **1-7 / Scroll Wheel:** Switch weapon | **R:** Reload | **B:** Buy menu | **I:** Inventory
- **E:** Cycle skin | **F:** Inspect | **Y:** Karambit spin | **Esc:** Main menu

## Challenges Faced
- **Movement & Aim Feel in 3D:** Tuning acceleration, friction, air control, recoil/scope behavior, and hit feedback so gameplay feels responsive rather than stiff.
- **Bot Navigation & Wave Scaling:** Balancing A* pathfinding and enemy behavior across difficulty levels (*Easy, Normal, Hard, Nightmare*) without sluggishness.
- **LAN Sync & Asset Paths:** Keeping multiplayer state consistent across local clients and ensuring relative paths for `cc_sounds/` and scripts work reliably regardless of working directory.
