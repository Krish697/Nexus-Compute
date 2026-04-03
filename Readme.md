# NexusCompute — How to Run Everything

A step-by-step guide for **both roles**: the **Master** (you, running the server) and the **Workers** (lab PC students donating compute).

---

## Architecture at a Glance

```
┌─────────────────────────────────────────────┐
│         MASTER PC  (your laptop/server)     │
│                                             │
│   app.py  ──►  http://<YOUR_IP>:5000        │
│   Flask + Socket.IO + Security + ParamSvr   │
└──────────────────┬──────────────────────────┘
                   │  Network (LAN / Wi-Fi)
          ┌────────┴────────┐
          ▼                 ▼
┌──────────────────┐  ┌──────────────────┐
│   LAB PC #1      │  │   LAB PC #2      │
│                  │  │                  │
│  engine.py       │  │  engine.py       │
│  (background)    │  │  (background)    │
│       │          │  │       │          │
│  worker_app.py   │  │  worker_app.py   │
│  (Tkinter GUI)   │  │  (Tkinter GUI)   │
│       │          │  │                  │
│  Docker Container│  │  Docker Container│
└──────────────────┘  └──────────────────┘
```

---

## Part 1 — Master Server Setup

### Prerequisites
- Python 3.10+
- pip

### 1. Install dependencies
```bash
cd NexusCompute
pip install -r requirements.txt
```

`requirements.txt` includes:
```
flask, flask-socketio, pandas, numpy, psutil, eventlet
```

### 2. Start the Master Server
```bash
python app.py
```

You should see:
```
⚡ NexusCompute Master Server (v2: Docker + Security)
🌐 Dashboard: http://localhost:5000
📡 Workers connect to: http://<YOUR_IP>:5000
🛡️  Security Scanner: ACTIVE
📊 Parameter Server: ACTIVE
🐳 Docker Image: hunter201105/nexus-base-image:latest
```

### 3. Open the Dashboard
Navigate to **http://localhost:5000** in your browser.

From here you can:
- 📊 Watch connected nodes in the **Live Node Grid**
- 📤 Upload tasks via the **Upload Task** tab
- 📈 Monitor individual node CPU/RAM via the **Node Monitor** tab

---

## Part 2 — Worker Setup (Lab PCs)

Each lab PC needs **Docker Desktop**, **Python 3.10+**, and a one-time pip install.

### Step 1 — Install Docker Desktop
Download from: https://www.docker.com/products/docker-desktop

Make sure Docker is running before starting the engine.

### Step 2 — Install Python dependencies

```bash
pip install flask flask-cors psutil requests pynput
# Optional (for real-time Socket.IO events):
pip install "python-socketio[client]"
```

### Step 3 — Pull the Docker base image (one-time, ~200 MB)
```bash
docker pull hunter201105/nexus-base-image:latest
```

Or let the **Tkinter app** do it for you via the **⬇ Pull Image** button.

### Step 4 — Launch the Worker Desktop App
The app **auto-starts the engine** in the background — you only need ONE command:
```bash
cd NexusCompute\engine
python worker_app.py --master http://<MASTER_IP>:5000
```

Replace `<MASTER_IP>` with the IP shown in the Master's startup banner.

Options:
| Flag | Default | Description |
|------|---------|-------------|
| `--master` | `http://localhost:5000` | Master server URL |
| `--port` | `8080` | Local engine port (auto-started) |
| `--engine` | `http://localhost:8080` | Engine URL (if engine is already running elsewhere) |
| `--no-engine` | off | Skip auto-start (use if engine is running separately) |

> **Tip:** Students can leave this app open in the background. The Guardian automatically pauses the Docker container when they start typing/clicking, and resumes it after 30 seconds of inactivity.

---

## Worker App — States Reference (4-State System)

### Node Grid — 4 States
| State | Color | Meaning |
|-------|-------|---------|
| 🟢 **Idle** | Green | Connected, no task — ready to receive work |
| 🔴 **Computing** | Red | Actively running a Docker shard container |
| 🟡 **User Active** | Amber | Guardian detected user at keyboard — container paused automatically |
| ⚫ **Offline** | Grey | Node hasn't sent a heartbeat in >30s — will be removed after 60s |

### Task Status (Current Task card in Worker App)
| State | Emoji | Meaning |
|-------|-------|---------|
| **Idle** | 🟢 | No task assigned — waiting for work |
| **Computing** | 🔴 | Docker container is running a shard |
| **User Active** | 🟡 | Container paused — user is using this PC |

### Guardian Anti-Lag (Guardian card)
| State | Meaning |
|-------|---------|
| 🟢 **User idle** | No mouse/keyboard activity — container runs freely |
| 🟡 **User detected** | Student is using the PC — container auto-paused |

### Container Status
| Value | Meaning |
|-------|---------|
| `starting` 🔵 | Container is being created (task just received) |
| `running` 🟢 | Docker container is active and processing |
| `paused` 🟡 | Container suspended (Guardian or manual) |
| `exited` ⚫ | Container finished or was stopped |
| `no_container` ⚫ | No container created yet |
| `error` 🔴 | Container crashed |

### Master Connection
| Value | Meaning |
|-------|---------|
| ✅ **Connected** | Engine is connected to master via Socket.IO/HTTP |
| ❌ **Offline** | Engine can't reach master (check network/firewall) |

### Controls
| Button | Action |
|--------|--------|
| ⏸ **Pause** | Manually pause the Docker container |
| ▶ **Resume** | Resume a paused container |
| ⏹ **Stop** | Kill the current container (terminates the shard) |
| ⬇ **Pull Image** | Download/update the Docker base image |
| ☑ **Donate CPU** | Toggle whether to accept compute tasks |

---

## Part 3 — Upload a Task (Master Dashboard)

1. Go to **http://localhost:5000** → **Upload Task** tab
2. Drop a **CSV dataset** (the data to be processed)
3. Drop a **Python script** (ML processing logic)
4. Choose **Task Type**:
   - `📊 CSV Merge` — classic distributed data processing
   - `📐 Gradient Averaging` — federated ML training (set number of rounds)
5. Click **🚀 Execute Task**

The Master will:
1. 🛡️ **Scan the script** for dangerous code (eval, os.system, etc.)
2. ✂️ **Shard the dataset** across available workers
3. 📡 **Distribute the task** to lab PCs via Socket.IO
4. 🐳 **Each lab PC** starts a Docker container with the shard injected via env vars
5. 📥 **Results** are POSTed back and merged (CSV) or averaged (gradients)

---

## Part 4 — Task Types Explained

### CSV Merge (Classic Distributed)
- Dataset is split into N equally-sized shards
- Each worker processes its shard with your Python script
- Results are merged into one final CSV
- Download via **⬇ Download** button when status = `completed`

### Gradient Averaging (Federated ML)
- Each worker trains a model on its data shard
- After each **round**, workers POST model weights to the Master
- Master averages weights: **W_avg = Σ W_i / N**
- Workers download global weights and start the next round
- No raw data ever leaves the lab PC — only gradients travel the network
- Download final weights via **📐 Weights** button

---

## Part 5 — Security Scanner

Every uploaded script is scanned **before** any shard is created. Scripts are rejected if they contain:

| Severity | Examples |
|----------|---------|
| 🚨 **Critical** (auto-blocked) | `eval()`, `exec()`, `os.system()`, `subprocess`, Docker socket access |
| ⚠️ **Warning** (score penalty) | `pickle.load()`, direct file writes to `/etc`, raw network sockets |

A **security score** (0–100) is shown in the **Security** column. Green ✅ = safe.

---

## Part 6 — Guardian Anti-Lag

The Guardian runs on every lab PC inside the Engine:

```
User moves mouse/types  →  Engine pauses Docker container instantly
User idle for 30s       →  Engine resumes Docker container quietly
```

- Uses `pynput` to listen for mouse and keyboard events
- Calls `docker pause` / `docker unpause` — the student never notices
- Manual override available via **⏸ Pause** / **▶ Resume** in the Worker App

---

## ✅ Two-Laptop Setup (Remote Worker)

This is the exact setup for using **Laptop A as the Master** and **Laptop B as a Worker**.

### Step 1 — Find the Master's IP address

On **Laptop A** (Master), open PowerShell and run:
```powershell
ipconfig
```
Look for **IPv4 Address** under your active adapter (Wi-Fi or Ethernet).
Example: `192.168.1.42`

> Both laptops **must be on the same Wi-Fi network / LAN** for this to work.

### Step 2 — Start the Master on Laptop A
```bash
# In the project folder:
python app.py
```
The server binds to `0.0.0.0:5000` — this means it's accessible from the whole network automatically.

### Step 3 — Allow port 5000 through the firewall on Laptop A
Paste this into **PowerShell as Administrator**:
```powershell
New-NetFirewallRule -DisplayName "NexusCompute" -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow
```

### Step 4 — Test from Laptop B's browser
Open a browser on **Laptop B** and go to:
```
http://192.168.1.42:5000
```
If the NexusCompute dashboard loads — you're good. ✅

### Step 5 — Start the Worker on Laptop B
Copy the `engine/` folder to Laptop B (or clone the repo), then:
```bash
pip install flask flask-cors psutil requests pynput
pip install "python-socketio[client]"

# Install Docker Desktop on Laptop B too, then:
docker pull hunter201105/nexus-base-image:latest

# Start the Worker App pointing to Laptop A's IP:
cd engine
python worker_app.py --master http://192.168.1.42:5000
```

### Step 6 — Verify connection
- Laptop B's Worker App should show ✅ **Connected**
- Laptop A's dashboard → **Live Node Grid** → Laptop B should appear as 🟢 **Idle**
- Upload a task — Laptop B's node card should turn 🔴 **Computing**

---

### Quick summary: what goes where
| Laptop | Role | Commands |
|--------|------|----------|
| **Laptop A** | Master Server + Dashboard | `python app.py` |
| **Laptop B** | Worker Node | `python engine/worker_app.py --master http://<A_IP>:5000` |

---

> **Tip:** You can add as many worker laptops as you want — just repeat Step 5 on each machine.
> Each will automatically register itself and appear in the Node Grid.

| Problem | Fix |
|---------|-----|
| Engine can't connect to Master | Check firewall, make sure Master is on `0.0.0.0:5000`, use `--master http://<IP>:5000` |
| `Docker not available` in GUI | Start Docker Desktop, wait for it to fully load |
| `requests not installed` | `pip install requests` |
| `pynput` fails on Windows | Run as administrator, or Guardian falls back to pass-through mode |
| Container stuck in `paused` | Click **▶ Resume** in the Worker App, or wait 30s |
| Script rejected by scanner | Remove `os.system`, `eval`, `exec`, `subprocess` calls from your script |
| Image pull slow | Run `docker pull hunter201105/nexus-base-image:latest` manually first |

---

## Quick Reference — All Commands

```bash
# ── MASTER ──────────────────────────────────────────────────
python app.py                          # Start master server

# ── WORKER (each lab PC) ────────────────────────────────────
python engine\engine.py --master http://<IP>:5000   # Start engine
python engine\worker_app.py                         # Start GUI

# ── DOCKER ──────────────────────────────────────────────────
docker pull hunter201105/nexus-base-image:latest    # Pull image
docker build -t nexus-base-image docker/            # Build locally
docker push hunter201105/nexus-base-image:latest    # Push to Hub
```

---

*NexusCompute · EC601 Eclipse 6.0 · Campus Cloud v2*
