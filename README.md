# MyLoop

Windows tray application that keeps SSH SOCKS5 tunnels alive with auto-reconnect.

## Features

- Manages multiple SSH tunnels simultaneously
- Auto-reconnects on disconnect
- System tray icon: green (all connected) / yellow (partial) / red (none)
- Dark-themed log window with color-coded output
- Settings window — add, edit, delete tunnels without restart
- Config saved to `myloop.json` next to the script
- `customtkinter` auto-installed on first run if missing

## Screenshots

![Context menu](screenshots/context_menu.png)

![Log window](screenshots/log_windows.png)

![Settings window](screenshots/settings_windows.png)

## Requirements

- Windows 10+
- Python 3.10+
- OpenSSH (`ssh.exe` in PATH — included in Windows 10 since 2018)

## Install

```bat
pip install -r requirements.txt
```

## Run

```bat
pythonw myloop.pyw
```

Or double-click `myloop.pyw` — no console window will appear.

## Configuration

On first launch, `myloop.json` is created with a default tunnel entry.  
Edit tunnels via **tray → Настройки...** or directly in the JSON file.

```json
[
  {
    "name": "my-server",
    "host": "1.2.3.4",
    "user": "root",
    "ssh_port": 22,
    "socks_port": 5086,
    "restart_delay": 5,
    "enabled": true
  }
]
```

> **Note:** `myloop.json` is excluded from git (`.gitignore`) — it may contain sensitive host addresses.

## SSH key auth

The app uses the system `ssh` client, so standard key auth applies.  
Make sure your key is added to `~/.ssh/` and the server has your public key in `authorized_keys`.

## Tray menu

| Item | Action |
|------|--------|
| Настройки... | Open settings window |
| Открыть лог | Open live log window |
| ● tunnel-name → Перезапустить | Force-reconnect that tunnel |
| Выход | Stop all tunnels and exit |

## License

MIT
