"""
HLD Projects - Master Launcher
Run: python start_all.py
Starts all 5 FastAPI servers on ports 8001-8005
"""
import subprocess
import sys
import os
import time
import webbrowser

PROJECTS = [
    {"name": "URL Shortener",     "dir": "01_url_shortener", "port": 8001, "color": "\033[94m"},
    {"name": "Rate Limiter",      "dir": "02_rate_limiter",  "port": 8002, "color": "\033[93m"},
    {"name": "Chat Application",  "dir": "03_chat_app",      "port": 8003, "color": "\033[92m"},
    {"name": "News Feed",         "dir": "04_news_feed",     "port": 8004, "color": "\033[95m"},
    {"name": "Ticket Booking",    "dir": "05_ticket_booking","port": 8005, "color": "\033[91m"},
]

RESET = "\033[0m"
BOLD  = "\033[1m"

def banner():
    print(f"""
{BOLD}\033[96m
╔══════════════════════════════════════════════════════╗
║         HLD Projects — Backend Engineering           ║
║         FastAPI + Vanilla JS  |  5 Projects          ║
╚══════════════════════════════════════════════════════╝
{RESET}""")

def main():
    banner()
    processes = []
    base = os.path.dirname(os.path.abspath(__file__))

    for p in PROJECTS:
        project_dir = os.path.join(base, p["dir"])
        cmd = [sys.executable, "-m", "uvicorn", "main:app",
               "--host", "0.0.0.0", "--port", str(p["port"]), "--reload"]
        proc = subprocess.Popen(cmd, cwd=project_dir,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes.append(proc)
        print(f"  {p['color']}● {p['name']:<22}{RESET} → http://localhost:{p['port']}")
        time.sleep(0.3)

    print(f"\n{BOLD}  All servers started. Press Ctrl+C to stop all.{RESET}\n")

    # Open each project in browser
    time.sleep(2)
    for p in PROJECTS:
        webbrowser.open(f"http://localhost:{p['port']}")
        time.sleep(0.5)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print(f"\n{BOLD}Stopping all servers...{RESET}")
        for proc in processes:
            proc.terminate()
        print("Done.")

if __name__ == "__main__":
    main()
