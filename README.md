# 🎬 AI Director Studio

A local, autonomous AI video editing studio powered by your **FreeLLMAPI** proxy and **Apple Silicon Hardware Accelerated FFmpeg**. 

Zero subscriptions, zero watermarks, and 100% private on your machine.

---

## ⚡ Superpowers (Why this crushes $47 "Creator OS")

| Feature | Yonko Media's "Creator OS" | Your AI Director Studio |
| :--- | :--- | :--- |
| **Subscription Cost** | Requires $20/mo Claude Pro | **$0 / month (1.2 Billion Free Tokens)** |
| **Pacing Latency** | 10–25s Claude processing | **0.3s ultra-fast Groq LPU response** |
| **Video Processing** | Standard CPU ffmpeg | **Apple Silicon VideoToolbox Hardware Acceleration** |
| **Interface** | Terminal CLI scripts | **Full Dark-Mode Web Studio (Localhost:8000)** |
| **Visual Retention** | Manual cuts | **Automated 1.15x Kinetic Zoom Punch-ins** |
| **Audio Mastering** | Raw audio cut | **-14 LUFS Broadcast Normalization (Reels/Shorts standard)** |

---

## 🚀 Quick Start

1. Make sure your **FreeLLMAPI** proxy is running on your Mac (`http://127.0.0.1:31415`).
2. Run the start script:
   ```bash
   cd ~/Downloads/"ai director"
   ./start.sh
   ```
3. Open your browser at:
   👉 **http://localhost:8000**

---

## 🎛️ Studio Controls & Features

* **Drag-and-Drop Raw Footage:** Drop in any vertical or horizontal video (MP4, MOV, ProRes).
* **Silence Cut Sensitivity:** Dial in the exact pause duration (e.g., cut gaps > 0.38s).
* **Kinetic Zoom Punch-Ins:** Re-engages viewer attention every 2–4 seconds by magnifying punchy sentences 1.15x.
* **Broadcast Audio Master:** Automatically evens out loud and quiet parts to the exact -14 LUFS standard.
* **Interactive Visual Timeline:** Color-coded visualization showing Speech Kept (Green), Zoom Punch-Ins (Yellow), and Eliminated Silences (Red).
* **Dual Side-by-Side Player:** Compare your raw footage against the AI-cut output with exact retention statistics.
* **1-Click Master MP4 Export:** Rendered directly to your `exports/` folder with zero compression loss.
