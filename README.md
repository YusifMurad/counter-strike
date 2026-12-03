# Counter-Clone 2 & Counter-Lan

A 3D Counter-Strike style FPS game built with Python and **Ursina Engine**, featuring both single-player wave defense against bots and offline local-network (LAN) multiplayer.

## Features
- **Single-Player Mode (`Counter_Single_Player.py`):** Wave-based survival against bots using A* pathfinding across 4 difficulty levels (*Easy, Normal, Hard, Nightmare*).
- **LAN Multiplayer (`Counter_Multiple.py`):** Offline local network matches for up to 10 players in *Free-For-All (FFA)* or *Team* modes.
- **Source / CS2 Style Movement:** Acceleration, ground friction, and air movement mechanics.
- **Weapons, Skins & Progression:** Rifle, AWP, Pistol, Deagle, SMG, Shotgun, and Karambit, with procedural skins, case opening, and missions.
- **Tactical Radar & Audio:** Top-right radar, procedurally generated sound effects, and custom audio support in `cc_sounds/`.

## Installation
git clone [https://github.com/YusifMurad/counter-strike.git](https://github.com/YusifMurad/counter-strike.git)
cd counter-strike
pip install -r requirements.txt

## How to Run
- **Single-Player:** `python3 Counter_Single_Player.py`
- **Multiplayer (LAN):** `python3 Counter_Multiple.py`

## Controls
- **WASD:** Move | **Space:** Jump | **Shift:** Walk quietly | **Ctrl:** Crouch
- **Left Click:** Shoot / Karambit slash | **Right Click:** Aim / Scope / Karambit stab
- **1-7 / Scroll Wheel:** Switch weapon | **R:** Reload | **B:** Buy menu | **I:** Inventory
- **E:** Cycle skin | **F:** Inspect | **Y:** Karambit spin | **Esc:** Main menu
