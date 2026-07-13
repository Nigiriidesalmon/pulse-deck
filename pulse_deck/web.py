import argparse
import asyncio
import glob
import json
import os
import platform
import random
import re
import sqlite3
import subprocess
import time
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
import uvicorn

from .ffmpeg_utils import get_ffmpeg_exe
from .mix_engine import (
    DEFAULT_RENDER_WINDOW,
    HARD_MAX_RENDER_TRACKS,
    build_ffmpeg_command,
    build_filter_graph,
    build_mix_program,
    write_filter_script,
)
from .shared_stream import SharedFFmpegBroadcaster, StreamLaunch

app = FastAPI(title="Pulse Deck", version="0.1.0")

AUDIO_EXTENSIONS = (".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg")
DURATION_CACHE = {}
LIBRARY_FILE_CACHE = {}
LIBRARY_CACHE_TTL_SEC = 3.0
ANALYSIS_CACHE = {"key": None, "value": {}}
ACTIVE_STREAM = {
    "genre": "ALL",
    "started_at": 0.0,
    "files": [],
    "durations": [],
    "mode": "Shuffle",
    "technique": "Direct",
    "metadata": {},
    "program": None,
    "session_id": 0,
    "status": "Idle",
    "error": "",
}
MIX_BROADCASTER = None

HTML_CONTENT = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Pulse Deck</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet">
    <style>
        *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

        :root {
            --acid:   #C8FF00;
            --hot:    #FF2D6B;
            --ink:    #08080F;
            --panel:  #0E0E1A;
            --border: rgba(200,255,0,0.15);
        }

        body {
            background: var(--ink);
            color: #fff;
            font-family: 'Space Mono', monospace;
            min-height: 100vh;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            overflow: hidden;
            position: relative;
        }

        /* Grain overlay */
        body::before {
            content: '';
            position: fixed;
            inset: 0;
            background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 256 256' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='noise'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='4' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23noise)' opacity='0.04'/%3E%3C/svg%3E");
            pointer-events: none;
            z-index: 100;
            opacity: 0.6;
        }

        /* Radial glow behind everything */
        .glow-orb {
            position: fixed;
            width: 80vw;
            height: 80vw;
            border-radius: 50%;
            background: radial-gradient(circle, rgba(200,255,0,0.06) 0%, transparent 70%);
            top: 50%;
            left: 50%;
            transform: translate(-50%, -50%);
            pointer-events: none;
            transition: opacity 1s ease;
        }
        .glow-orb.active {
            animation: orbPulse 2s ease-in-out infinite alternate;
        }
        @keyframes orbPulse {
            from { transform: translate(-50%, -50%) scale(1);   opacity: 0.7; }
            to   { transform: translate(-50%, -50%) scale(1.15); opacity: 1;  }
        }

        /* Main card */
        .card {
            position: relative;
            z-index: 10;
            background: var(--panel);
            border: 1px solid var(--border);
            border-radius: 4px;
            padding: 40px 40px 32px;
            width: min(580px, 94vw);
            display: flex;
            flex-direction: column;
            gap: 28px;
        }

        /* Header row */
        .header {
            display: flex;
            align-items: flex-start;
            justify-content: space-between;
        }
        .title-block {}
        .title-block .label {
            font-size: 10px;
            letter-spacing: 4px;
            color: var(--acid);
            text-transform: uppercase;
            margin-bottom: 4px;
        }
        .title-block h1 {
            font-family: 'Bebas Neue', sans-serif;
            font-size: clamp(2.4rem, 6vw, 3.6rem);
            line-height: 1;
            letter-spacing: 2px;
            background: linear-gradient(135deg, #fff 40%, var(--acid));
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .live-badge {
            display: flex;
            align-items: center;
            gap: 7px;
            font-size: 10px;
            letter-spacing: 3px;
            color: #666;
            text-transform: uppercase;
            padding-top: 6px;
            transition: color 0.4s;
        }
        .live-badge.on { color: var(--acid); }
        .live-dot {
            width: 7px; height: 7px;
            border-radius: 50%;
            background: #333;
            transition: background 0.4s, box-shadow 0.4s;
        }
        .live-badge.on .live-dot {
            background: var(--acid);
            box-shadow: 0 0 8px var(--acid);
            animation: blink 1.2s ease-in-out infinite;
        }
        @keyframes blink { 50% { opacity: 0.3; } }

        /* Waveform canvas */
        .viz-wrap {
            position: relative;
            background: #06060E;
            border: 1px solid var(--border);
            border-radius: 3px;
            overflow: hidden;
            height: 130px;
        }
        canvas {
            display: block;
            width: 100%;
            height: 100%;
        }
        .viz-idle {
            position: absolute;
            inset: 0;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 11px;
            letter-spacing: 3px;
            color: #333;
            text-transform: uppercase;
            transition: opacity 0.5s;
        }

        /* Volume / level bar */
        .meter-row {
            display: flex;
            align-items: center;
            gap: 12px;
        }
        .meter-label {
            font-size: 9px;
            letter-spacing: 3px;
            color: #444;
            text-transform: uppercase;
            white-space: nowrap;
        }
        .meter-track {
            flex: 1;
            height: 4px;
            background: #1a1a28;
            border-radius: 2px;
            overflow: hidden;
            position: relative;
        }
        .meter-fill {
            height: 100%;
            width: 0%;
            border-radius: 2px;
            background: linear-gradient(90deg, var(--acid), #00ffaa);
            transition: width 0.08s linear;
            position: relative;
        }
        .meter-fill::after {
            content: '';
            position: absolute;
            right: 0; top: 0; bottom: 0;
            width: 3px;
            background: #fff;
            border-radius: 2px;
            opacity: 0.8;
        }
        .meter-val {
            font-size: 9px;
            letter-spacing: 1px;
            color: #444;
            min-width: 32px;
            text-align: right;
        }

        .progress-panel {
            display: grid;
            gap: 8px;
        }
        .progress-head {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            font-size: 9px;
            letter-spacing: 2px;
            color: #555;
            text-transform: uppercase;
        }
        .progress-track {
            height: 8px;
            background: #161625;
            border: 1px solid rgba(255,255,255,0.04);
            border-radius: 3px;
            overflow: hidden;
        }
        .progress-fill {
            height: 100%;
            width: 0%;
            background: linear-gradient(90deg, var(--acid), #00ffaa, var(--hot));
            transition: width 0.35s linear;
        }

        /* Controls row */
        .controls {
            display: flex;
            align-items: center;
            gap: 12px;
        }
        .genre-select {
            background: #06060E;
            color: #fff;
            border: 1px solid var(--border);
            border-radius: 3px;
            padding: 13px 10px;
            font-family: 'Space Mono', monospace;
            font-size: 0.72rem;
            letter-spacing: 1px;
            min-width: 118px;
            outline: none;
            text-transform: uppercase;
        }
        .genre-select:focus { border-color: var(--acid); }
        .btn-tune {
            flex: 1;
            background: var(--acid);
            color: var(--ink);
            border: none;
            border-radius: 3px;
            padding: 14px 0;
            font-family: 'Bebas Neue', sans-serif;
            font-size: 1.3rem;
            letter-spacing: 3px;
            cursor: pointer;
            transition: background 0.2s, transform 0.1s, box-shadow 0.2s;
        }
        .btn-tune:hover { box-shadow: 0 0 24px rgba(200,255,0,0.4); }
        .btn-tune:active { transform: scale(0.98); }
        .btn-tune.stop {
            background: transparent;
            color: var(--hot);
            border: 1px solid var(--hot);
            box-shadow: none;
        }
        .btn-tune.stop:hover { box-shadow: 0 0 20px rgba(255,45,107,0.3); }

        /* Vol knob */
        .vol-group {
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 5px;
        }
        .vol-group label { font-size: 8px; letter-spacing: 2px; color: #444; text-transform: uppercase; }
        input[type=range] {
            -webkit-appearance: none;
            appearance: none;
            writing-mode: vertical-lr;
            direction: rtl;
            height: 52px;
            width: 4px;
            background: #1a1a28;
            border-radius: 2px;
            outline: none;
            cursor: pointer;
        }
        input[type=range]::-webkit-slider-thumb {
            -webkit-appearance: none;
            width: 14px; height: 14px;
            border-radius: 50%;
            background: var(--acid);
            box-shadow: 0 0 8px var(--acid);
            margin-left: -5px;
        }

        /* Stats strip */
        .stats {
            display: flex;
            gap: 0;
            border-top: 1px solid var(--border);
            padding-top: 16px;
        }
        .stat {
            flex: 1;
            display: flex;
            flex-direction: column;
            gap: 4px;
        }
        .stat + .stat { border-left: 1px solid var(--border); padding-left: 20px; }
        .stat .s-label { font-size: 9px; letter-spacing: 3px; color: #444; text-transform: uppercase; }
        .stat .s-val   { font-size: 1.05rem; font-weight: 700; color: #fff; transition: color 0.3s; }
        .stat .s-val.acid { color: var(--acid); }

        .queue {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 14px;
            border-top: 1px solid var(--border);
            padding-top: 16px;
        }
        .queue-item {
            min-width: 0;
            display: flex;
            flex-direction: column;
            gap: 5px;
        }
        .queue-label {
            font-size: 9px;
            letter-spacing: 3px;
            color: #444;
            text-transform: uppercase;
        }
        .queue-title {
            color: #fff;
            font-size: 0.92rem;
            line-height: 1.25;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        .queue-meta {
            color: #555;
            font-size: 0.68rem;
            line-height: 1.2;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        .queue-title.acid { color: var(--acid); }

        /* Rework: compact visual deck */
        :root {
            --acid: #d8ff2f;
            --hot: #ff4fd8;
            --violet: #7b3cff;
            --violet-soft: #b89cff;
            --ink: #090712;
            --panel: rgba(20, 14, 38, 0.82);
            --panel-strong: rgba(35, 24, 66, 0.88);
            --line: rgba(216, 255, 47, 0.16);
            --muted: #9086ad;
        }

        body {
            background:
                linear-gradient(135deg, rgba(123,60,255,0.22) 0%, transparent 34%),
                linear-gradient(225deg, rgba(216,255,47,0.10) 0%, transparent 26%),
                #090712;
            color: #fff;
            font-family: 'Inter', system-ui, sans-serif;
            padding: 22px;
            justify-content: center;
            overflow: auto;
        }
        body::before {
            background-image:
                linear-gradient(rgba(255,255,255,0.035) 1px, transparent 1px),
                linear-gradient(90deg, rgba(255,255,255,0.035) 1px, transparent 1px);
            background-size: 42px 42px;
            opacity: 0.38;
        }
        .glow-orb { display: none; }

        .card {
            width: min(980px, 96vw);
            min-height: min(720px, calc(100vh - 44px));
            background: var(--panel);
            border: 1px solid rgba(255,255,255,0.10);
            border-radius: 8px;
            padding: 24px;
            gap: 18px;
            box-shadow: 0 28px 90px rgba(0,0,0,0.42);
            backdrop-filter: blur(18px);
            display: grid;
            grid-template-columns: minmax(0, 1.35fr) minmax(290px, 0.65fr);
            grid-template-areas:
                "header header"
                "viz side"
                "progress stats"
                "meter stats"
                "queue queue";
            align-content: start;
        }
        .header { grid-area: header; align-items: center; }
        .title-block .label {
            font-family: 'Inter', system-ui, sans-serif;
            color: var(--acid);
            letter-spacing: 0.22em;
            font-size: 0.7rem;
            margin-bottom: 8px;
        }
        .title-block h1 {
            font-family: 'Space Grotesk', system-ui, sans-serif;
            font-size: clamp(2.2rem, 5vw, 4.6rem);
            letter-spacing: 0;
            color: #fff;
            background: none;
            -webkit-text-fill-color: currentColor;
        }
        .live-badge {
            background: rgba(255,255,255,0.06);
            border: 1px solid rgba(255,255,255,0.10);
            border-radius: 999px;
            padding: 10px 13px;
            color: var(--muted);
            letter-spacing: 0.18em;
        }
        .live-badge.on {
            color: var(--acid);
            border-color: rgba(216,255,47,0.36);
            background: rgba(216,255,47,0.08);
        }

        .viz-wrap {
            grid-area: viz;
            height: clamp(260px, 43vh, 420px);
            background: linear-gradient(180deg, rgba(21,12,46,0.96), rgba(7,6,18,0.98));
            border: 1px solid rgba(216,255,47,0.18);
            border-radius: 8px;
            box-shadow: inset 0 0 0 1px rgba(255,255,255,0.04);
        }
        .viz-wrap::after {
            content: '';
            position: absolute;
            inset: 0;
            background: linear-gradient(180deg, transparent 0%, rgba(216,255,47,0.05) 50%, transparent 100%);
            pointer-events: none;
        }
        .viz-idle {
            color: rgba(255,255,255,0.24);
            font-family: 'Inter', system-ui, sans-serif;
            letter-spacing: 0.2em;
            pointer-events: none;
            z-index: 2;
        }
        .viz-modes {
            position: absolute;
            top: 14px;
            right: 14px;
            z-index: 5;
            display: inline-flex;
            gap: 4px;
            padding: 4px;
            background: rgba(5,5,15,0.72);
            border: 1px solid rgba(255,255,255,0.10);
            border-radius: 8px;
            backdrop-filter: blur(10px);
        }
        .viz-mode {
            border: 0;
            border-radius: 6px;
            padding: 8px 11px;
            background: transparent;
            color: var(--muted);
            font-family: 'Inter', system-ui, sans-serif;
            font-size: 0.64rem;
            font-weight: 700;
            letter-spacing: 0.08em;
            text-transform: uppercase;
            cursor: pointer;
            transition: background 0.18s ease, color 0.18s ease;
        }
        .viz-mode:hover {
            color: #fff;
        }
        .viz-mode.active {
            color: #100a22;
            background: var(--acid);
        }

        .controls {
            grid-area: side;
            align-self: stretch;
            flex-direction: column;
            justify-content: center;
            gap: 18px;
            background: var(--panel-strong);
            border: 1px solid rgba(255,255,255,0.09);
            border-radius: 8px;
            padding: 22px;
        }
        .genre-select {
            width: 100%;
            min-width: 0;
            background: rgba(5,5,15,0.66);
            border-color: rgba(216,255,47,0.24);
            color: #fff;
            font-family: 'Inter', system-ui, sans-serif;
            font-weight: 700;
            font-size: 0.86rem;
            letter-spacing: 0.08em;
            padding: 15px 14px;
        }
        .btn-tune {
            width: 100%;
            flex: none;
            min-height: 118px;
            border-radius: 8px;
            font-family: 'Space Grotesk', system-ui, sans-serif;
            font-size: clamp(2rem, 4vw, 3.2rem);
            font-weight: 700;
            letter-spacing: 0;
            background: var(--acid);
            color: #100a22;
        }
        .btn-tune.stop {
            background: rgba(255,79,216,0.10);
            color: var(--hot);
            border-color: rgba(255,79,216,0.55);
        }
        .vol-group {
            width: 100%;
            display: grid;
            grid-template-columns: auto minmax(0, 1fr);
            align-items: center;
            gap: 14px;
            background: rgba(5,5,15,0.42);
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 8px;
            padding: 14px;
        }
        .vol-group label {
            color: var(--muted);
            font-family: 'Inter', system-ui, sans-serif;
            letter-spacing: 0.16em;
            min-width: 44px;
        }
        input[type=range] {
            writing-mode: horizontal-tb;
            direction: ltr;
            width: 100%;
            height: 6px;
            margin: 0;
            background: transparent;
        }
        input[type=range]::-webkit-slider-runnable-track {
            height: 6px;
            border-radius: 999px;
            background: linear-gradient(90deg, var(--violet), var(--acid));
        }
        input[type=range]::-webkit-slider-thumb {
            -webkit-appearance: none;
            width: 18px;
            height: 18px;
            border-radius: 50%;
            background: var(--acid);
            border: 3px solid #130b28;
            box-shadow: 0 0 18px rgba(216,255,47,0.55);
            margin-top: -6px;
        }

        .progress-panel { grid-area: progress; }
        .meter-row { grid-area: meter; }
        .progress-head, .meter-label, .meter-val, .stat .s-label, .queue-label {
            color: var(--muted);
            font-family: 'Inter', system-ui, sans-serif;
            letter-spacing: 0.16em;
        }
        .progress-track {
            height: 11px;
            background: rgba(255,255,255,0.08);
            border-color: rgba(255,255,255,0.06);
            position: relative;
        }
        .progress-fill {
            background: linear-gradient(90deg, var(--violet), var(--acid));
            position: relative;
        }
        .progress-fill::after {
            content: '';
            position: absolute;
            right: -6px;
            top: 50%;
            width: 13px;
            height: 13px;
            border-radius: 50%;
            background: var(--acid);
            box-shadow: 0 0 16px rgba(216,255,47,0.72);
            transform: translateY(-50%);
        }
        .meter-track {
            height: 7px;
            background: rgba(255,255,255,0.08);
        }
        .meter-fill {
            background: linear-gradient(90deg, var(--violet-soft), var(--acid));
        }

        .stats {
            grid-area: stats;
            align-self: stretch;
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 12px;
            border-top: 0;
            padding: 0;
        }
        .stat {
            background: rgba(0,0,0,0.16);
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 8px;
            padding: 12px;
        }
        .stat + .stat { border-left: 1px solid rgba(255,255,255,0.08); padding-left: 12px; }
        .stat .s-val {
            font-family: 'Space Grotesk', system-ui, sans-serif;
            font-size: 1.1rem;
        }
        .stat .s-val.acid { color: var(--acid); }

        .queue {
            grid-area: queue;
            border-top-color: rgba(255,255,255,0.08);
            gap: 18px;
            grid-template-columns: 1.15fr 1fr 1fr;
        }
        .queue-item {
            background: rgba(255,255,255,0.045);
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 8px;
            padding: 16px;
        }
        .queue-title {
            font-family: 'Space Grotesk', system-ui, sans-serif;
            font-size: clamp(1.05rem, 2vw, 1.4rem);
        }
        .queue-title.acid { color: var(--acid); }
        .queue-meta { color: var(--violet-soft); }
        .queue-list {
            margin: 0;
            padding: 0;
            list-style: none;
            display: grid;
            gap: 7px;
        }
        .queue-list li {
            min-width: 0;
            color: #fff;
            font-size: 0.8rem;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        .queue-list li span {
            color: var(--violet-soft);
            margin-right: 8px;
        }
        .dj-state {
            width: 100%;
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 10px;
        }
        .dj-state-item {
            background: rgba(5,5,15,0.42);
            border: 1px solid rgba(255,255,255,0.08);
            border-radius: 8px;
            padding: 12px;
            min-width: 0;
        }
        .dj-state-label {
            display: block;
            color: var(--muted);
            font-size: 0.62rem;
            letter-spacing: 0.16em;
            text-transform: uppercase;
            margin-bottom: 6px;
        }
        .dj-state-value {
            display: block;
            color: var(--acid);
            font-family: 'Space Grotesk', system-ui, sans-serif;
            font-size: 1.05rem;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        .dj-state-item:nth-child(3) {
            grid-column: 1 / -1;
        }
        .dj-state-item:nth-child(4) {
            display: none;
        }

        @media (min-width: 1440px) and (min-height: 850px) {
            body {
                padding: 32px;
            }
            .card {
                width: min(1540px, calc(100vw - 64px));
                height: min(1016px, calc(100vh - 64px));
                min-height: min(820px, calc(100vh - 64px));
                padding: clamp(22px, 2.2vh, 32px);
                gap: clamp(16px, 1.8vh, 24px);
                grid-template-columns: minmax(0, 2fr) minmax(380px, 0.78fr);
                grid-template-rows: auto minmax(360px, 1fr) auto auto auto;
                align-content: stretch;
            }
            .title-block h1 {
                font-size: clamp(4.2rem, 4.8vw, 5.6rem);
            }
            .title-block .label {
                font-size: 0.76rem;
            }
            .viz-wrap {
                height: 100%;
                min-height: 0;
            }
            .controls {
                height: 100%;
                min-height: 0;
                padding: 22px;
                gap: 16px;
                justify-content: flex-start;
            }
            .btn-tune {
                min-height: 120px;
                font-size: 3rem;
            }
            .genre-select {
                padding: 15px 16px;
                font-size: 0.92rem;
            }
            .vol-group {
                padding: 12px 14px;
            }
            .dj-state {
                gap: 10px;
            }
            .dj-state-item {
                padding: 10px 12px;
            }
            .dj-state-value {
                font-size: 0.95rem;
            }
            .stat {
                padding: 12px;
            }
            .stats {
                gap: 10px;
            }
            .progress-panel {
                gap: 10px;
            }
            .progress-track {
                height: 13px;
            }
            .meter-track {
                height: 9px;
            }
            .queue {
                gap: 24px;
                padding-top: 22px;
            }
            .queue-item {
                padding: 20px 22px;
                gap: 8px;
            }
            .queue-title {
                font-size: clamp(1.25rem, 1.5vw, 1.7rem);
            }
            .queue-meta,
            .queue-list li {
                font-size: 0.78rem;
            }
        }

        @media (min-width: 1440px) and (min-height: 850px) and (max-height: 1000px) {
            body {
                padding: 20px 28px;
            }
            .card {
                width: min(1540px, calc(100vw - 56px));
                height: auto;
                min-height: 0;
                padding: 22px 28px;
                gap: 16px 22px;
                grid-template-rows: auto clamp(390px, 42vh, 410px) auto auto auto;
            }
            .title-block .label {
                margin-bottom: 4px;
                font-size: 0.68rem;
            }
            .title-block h1 {
                font-size: 4.2rem;
            }
            .live-badge {
                padding: 8px 12px;
            }
            .controls {
                padding: 16px;
                gap: 12px;
            }
            .genre-select {
                padding: 12px 14px;
                font-size: 0.84rem;
            }
            .btn-tune {
                min-height: 92px;
                font-size: 2.5rem;
            }
            .vol-group {
                padding: 9px 12px;
            }
            .dj-state {
                gap: 8px;
            }
            .dj-state-item {
                padding: 8px 10px;
            }
            .dj-state-label {
                margin-bottom: 4px;
            }
            .dj-state-value {
                font-size: 0.88rem;
            }
            .stats {
                gap: 8px;
            }
            .stat {
                padding: 9px 10px;
            }
            .stat .s-val {
                font-size: 0.98rem;
            }
            .progress-panel {
                gap: 6px;
            }
            .progress-track {
                height: 10px;
            }
            .meter-row {
                min-height: 34px;
            }
            .queue {
                gap: 18px;
                padding-top: 14px;
            }
            .queue-item {
                padding: 13px 16px;
                gap: 5px;
            }
            .queue-title {
                font-size: 1.15rem;
            }
            .queue-meta,
            .queue-list li {
                font-size: 0.7rem;
            }
        }

        @media (max-width: 760px) {
            body { padding: 12px; }
            .card {
                grid-template-columns: 1fr;
                grid-template-areas:
                    "header"
                    "viz"
                    "progress"
                    "meter"
                    "side"
                    "stats"
                    "queue";
                min-height: auto;
                padding: 16px;
            }
            .header { align-items: flex-start; gap: 14px; }
            .controls { padding: 16px; }
            .stats {
                grid-area: stats;
                padding: 0;
                align-self: stretch;
            }
            .queue { grid-template-columns: 1fr; }
            .dj-state { grid-template-columns: 1fr; }
        }

        audio { display: none; }
    </style>
</head>
<body>
    <div class="glow-orb" id="glowOrb"></div>

    <div class="card">
        <div class="header">
            <div class="title-block">
                <div class="label">Autonomous Set</div>
                <h1>Pulse Deck</h1>
            </div>
            <div class="live-badge" id="liveBadge">
                <div class="live-dot"></div>
                OFFLINE
            </div>
        </div>

        <div class="viz-wrap">
            <div class="viz-modes" role="group" aria-label="Visualizer mode">
                <button class="viz-mode active" type="button" data-viz="spectrum" aria-pressed="true">Spectrum</button>
                <button class="viz-mode" type="button" data-viz="wave" aria-pressed="false">Wave</button>
                <button class="viz-mode" type="button" data-viz="radial" aria-pressed="false">Radial</button>
            </div>
            <canvas id="vizCanvas"></canvas>
            <div class="viz-idle" id="vizIdle">PRESS TUNE IN TO START</div>
        </div>

        <div class="meter-row">
            <span class="meter-label">LEVEL</span>
            <div class="meter-track">
                <div class="meter-fill" id="meterFill"></div>
            </div>
            <span class="meter-val" id="meterVal">–</span>
        </div>

        <div class="progress-panel">
            <div class="progress-head">
                <span id="elapsedTime">0:00</span>
                <span id="durationTime">0:00</span>
            </div>
            <div class="progress-track">
                <div class="progress-fill" id="trackProgress"></div>
            </div>
        </div>

        <div class="controls">
            <select class="genre-select" id="genreSelect" aria-label="Genre"></select>
            <button class="btn-tune" id="playBtn">TUNE IN</button>
            <div class="vol-group">
                <label>VOL</label>
                <input type="range" id="volSlider" min="0" max="1" step="0.02" value="0.85">
            </div>
            <div class="dj-state">
                <div class="dj-state-item">
                    <span class="dj-state-label">Mode</span>
                    <span class="dj-state-value" id="mixMode">Shuffle</span>
                </div>
                <div class="dj-state-item">
                    <span class="dj-state-label">Next Mix</span>
                    <span class="dj-state-value" id="mixTimer">—</span>
                </div>
                <div class="dj-state-item">
                    <span class="dj-state-label">Mix Plan</span>
                    <span class="dj-state-value" id="mixTechnique">Direct</span>
                </div>
                <div class="dj-state-item">
                    <span class="dj-state-label">Queue</span>
                    <span class="dj-state-value" id="queueSize">—</span>
                </div>
            </div>
        </div>

        <div class="stats">
            <div class="stat">
                <span class="s-label">Bitrate</span>
                <span class="s-val" id="statBitrate">—</span>
            </div>
            <div class="stat">
                <span class="s-label">Peak dB</span>
                <span class="s-val" id="statPeak">—</span>
            </div>
            <div class="stat">
                <span class="s-label">Freq Band</span>
                <span class="s-val" id="statFreq">—</span>
            </div>
            <div class="stat">
                <span class="s-label">Status</span>
                <span class="s-val" id="statStatus">Idle</span>
            </div>
        </div>

        <div class="queue">
            <div class="queue-item">
                <span class="queue-label">Now Playing</span>
                <span class="queue-title acid" id="nowTrack">—</span>
                <span class="queue-meta" id="nowMeta">—</span>
            </div>
            <div class="queue-item">
                <span class="queue-label">Next Up</span>
                <span class="queue-title" id="nextTrack">—</span>
                <span class="queue-meta" id="nextMeta">—</span>
            </div>
            <div class="queue-item">
                <span class="queue-label">Coming Next</span>
                <ul class="queue-list" id="queueList">
                    <li><span>01</span>—</li>
                </ul>
            </div>
        </div>
    </div>

    <audio id="audio" crossorigin="anonymous" preload="none"></audio>

    <script>
    (() => {
        const playBtn    = document.getElementById('playBtn');
        const audio      = document.getElementById('audio');
        const liveBadge  = document.getElementById('liveBadge');
        const glowOrb    = document.getElementById('glowOrb');
        const vizIdle    = document.getElementById('vizIdle');
        const meterFill  = document.getElementById('meterFill');
        const meterVal   = document.getElementById('meterVal');
        const trackProgress = document.getElementById('trackProgress');
        const elapsedTime = document.getElementById('elapsedTime');
        const durationTime = document.getElementById('durationTime');
        const volSlider  = document.getElementById('volSlider');
        const genreSelect = document.getElementById('genreSelect');
        const statBitrate = document.getElementById('statBitrate');
        const statPeak    = document.getElementById('statPeak');
        const statFreq    = document.getElementById('statFreq');
        const statStatus  = document.getElementById('statStatus');
        const nowTrack    = document.getElementById('nowTrack');
        const nextTrack   = document.getElementById('nextTrack');
        const nowMeta     = document.getElementById('nowMeta');
        const nextMeta    = document.getElementById('nextMeta');
        const mixMode     = document.getElementById('mixMode');
        const mixTimer    = document.getElementById('mixTimer');
        const mixTechnique = document.getElementById('mixTechnique');
        const queueSize   = document.getElementById('queueSize');
        const queueList   = document.getElementById('queueList');
        const vizModeButtons = Array.from(document.querySelectorAll('.viz-mode'));

        const canvas = document.getElementById('vizCanvas');
        const ctx    = canvas.getContext('2d');

        // Hi-DPI canvas
        function resizeCanvas() {
            const rect = canvas.parentElement.getBoundingClientRect();
            const dpr  = window.devicePixelRatio || 1;
            canvas.width  = rect.width  * dpr;
            canvas.height = rect.height * dpr;
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        }
        resizeCanvas();
        window.addEventListener('resize', resizeCanvas);

        let audioCtx, analyser, source, dataArray, timeDataArray, bufLen;
        let isPlaying = false;
        let peakHold  = 0;
        let peakTimer = 0;
        let animId    = null;
        let playRequestId = 0;
        let nowTimer = null;
        let vizMode = localStorage.getItem('pulseDeckViz') || 'spectrum';

        // Track real progress to avoid false reconnects
        let lastProgress = Date.now();

        // Volume slider
        volSlider.addEventListener('input', () => {
            if (audio) audio.volume = parseFloat(volSlider.value);
        });
        audio.volume = parseFloat(volSlider.value);

        function setVizMode(mode) {
            if (!['spectrum', 'wave', 'radial'].includes(mode)) mode = 'spectrum';
            vizMode = mode;
            localStorage.setItem('pulseDeckViz', mode);
            for (const button of vizModeButtons) {
                const active = button.dataset.viz === mode;
                button.classList.toggle('active', active);
                button.setAttribute('aria-pressed', active ? 'true' : 'false');
            }
        }

        for (const button of vizModeButtons) {
            button.addEventListener('click', () => setVizMode(button.dataset.viz));
        }
        setVizMode(vizMode);

        function streamUrl() {
            const genre = encodeURIComponent(genreSelect.value || 'ALL');
            return '/stream?genre=' + genre + '&t=' + Date.now();
        }

        function formatTime(totalSeconds) {
            const safe = Math.max(0, Math.floor(Number(totalSeconds) || 0));
            const minutes = Math.floor(safe / 60);
            const seconds = safe % 60;
            return minutes + ':' + String(seconds).padStart(2, '0');
        }

        function escapeHtml(value) {
            return String(value || '').replace(/[&<>"']/g, (char) => ({
                '&': '&amp;',
                '<': '&lt;',
                '>': '&gt;',
                '"': '&quot;',
                "'": '&#039;'
            })[char]);
        }

        function trackMeta(track, includeDuration = false) {
            if (!track) return '—';
            const parts = [];
            if (track.artist && track.artist !== 'Unknown Artist') parts.push(track.artist);
            if (track.bpm) parts.push(Math.round(track.bpm) + ' BPM');
            if (track.camelot_key && track.camelot_key !== 'Unknown') parts.push(track.camelot_key);
            if (Math.abs(track.tempo_adjust_pct || 0) >= 0.1) {
                const sign = track.tempo_adjust_pct > 0 ? '+' : '';
                parts.push('SYNC ' + sign + track.tempo_adjust_pct.toFixed(1) + '%');
            }
            if (!includeDuration && track.mix_out_sec && track.source_duration_sec
                && track.mix_out_sec < track.source_duration_sec - 2) {
                parts.push('OUT ' + formatTime(track.mix_out_sec));
            }
            if (includeDuration && track.duration_sec) parts.push(formatTime(track.duration_sec));
            return parts.length ? parts.join(' · ') : (includeDuration ? formatTime(track.duration_sec) : '—');
        }

        async function startStream() {
            const requestId = ++playRequestId;
            initAudio();
            audio.pause();
            audio.removeAttribute('src');
            audio.load();
            audio.src = streamUrl();
            audio.load();
            statStatus.textContent = 'Buffering';
            try {
                await audio.play();
                if (requestId === playRequestId) setPlaying(true);
            } catch(e) {
                if (requestId === playRequestId) {
                    statStatus.textContent = 'Error';
                    setPlaying(false);
                }
                console.error(e);
            }
        }

        async function loadGenres() {
            try {
                const res = await fetch('/genres');
                const data = await res.json();
                genreSelect.innerHTML = '';
                for (const genre of data.genres) {
                    const opt = document.createElement('option');
                    opt.value = genre;
                    opt.textContent = genre;
                    genreSelect.appendChild(opt);
                }
            } catch (e) {
                genreSelect.innerHTML = '<option value="ALL">ALL</option>';
            }
        }

        async function refreshNowPlaying() {
            try {
                const res = await fetch('/nowplaying?genre=' + encodeURIComponent(genreSelect.value || 'ALL') + '&t=' + Date.now());
                const data = await res.json();
                nowTrack.textContent = data.current ? data.current.title : '—';
                nextTrack.textContent = data.next ? data.next.title : '—';
                if (data.current) {
                    const elapsed = data.current.elapsed_sec || 0;
                    const duration = data.current.duration_sec || 0;
                    const pct = duration > 0 ? Math.min(100, (elapsed / duration) * 100) : 0;
                    elapsedTime.textContent = formatTime(elapsed);
                    durationTime.textContent = formatTime(duration);
                    trackProgress.style.width = pct.toFixed(1) + '%';
                    nowMeta.textContent = trackMeta(data.current);
                } else {
                    elapsedTime.textContent = '0:00';
                    durationTime.textContent = '0:00';
                    trackProgress.style.width = '0%';
                    nowMeta.textContent = '—';
                }
                nextMeta.textContent = trackMeta(data.next, true);
                mixMode.textContent = data.mode || 'Shuffle';
                mixTimer.textContent = data.remaining_sec ? formatTime(data.remaining_sec) : '—';
                const transition = data.transition || null;
                if (transition && transition.active) {
                    const pct = Math.round((transition.progress || 0) * 100);
                    mixTechnique.textContent = (transition.name || 'Blend') + ' · ' + pct + '%';
                    statStatus.textContent = 'Mix ' + transition.from_deck + ' → ' + transition.to_deck;
                } else {
                    mixTechnique.textContent = data.technique || 'Direct';
                    statStatus.textContent = data.stream_status === 'Buffering'
                        ? 'Buffering'
                        : (data.active_deck ? 'Deck ' + data.active_deck : 'Streaming');
                }
                queueSize.textContent = data.queue_size ? String(data.queue_size) : '—';
                if (Array.isArray(data.upcoming) && data.upcoming.length) {
                    queueList.innerHTML = data.upcoming.map((track, index) => {
                        const n = String(index + 1).padStart(2, '0');
                        const artist = track.artist && track.artist !== 'Unknown Artist' ? track.artist + ' — ' : '';
                        return '<li><span>' + n + '</span>' + escapeHtml(artist + track.title) + '</li>';
                    }).join('');
                } else {
                    queueList.innerHTML = '<li><span>01</span>—</li>';
                }
            } catch (e) {
                nowTrack.textContent = '—';
                nextTrack.textContent = '—';
                nowMeta.textContent = '—';
                nextMeta.textContent = '—';
                mixTimer.textContent = '—';
                queueSize.textContent = '—';
                queueList.innerHTML = '<li><span>01</span>—</li>';
            }
        }

        genreSelect.addEventListener('change', async () => {
            if (!isPlaying) return;
            await startStream();
        });
        loadGenres();

        // ── Init Web Audio ──────────────────────────────────────────
        function initAudio() {
            if (audioCtx) return;
            audioCtx = new (window.AudioContext || window.webkitAudioContext)();
            analyser  = audioCtx.createAnalyser();
            analyser.fftSize = 512;
            analyser.smoothingTimeConstant = 0.82;
            bufLen    = analyser.frequencyBinCount;
            dataArray = new Uint8Array(bufLen);
            timeDataArray = new Uint8Array(analyser.fftSize);
            source    = audioCtx.createMediaElementSource(audio);
            source.connect(analyser);
            analyser.connect(audioCtx.destination);
        }

        // ── Play / Stop ─────────────────────────────────────────────
        playBtn.addEventListener('click', async () => {
            if (!isPlaying) {
                await startStream();
            } else {
                playRequestId++;
                audio.pause();
                audio.src = '';
                setPlaying(false);
            }
        });

        function setPlaying(on) {
            isPlaying = on;
            playBtn.textContent = on ? 'STOP' : 'TUNE IN';
            playBtn.classList.toggle('stop', on);
            liveBadge.classList.toggle('on', on);
            liveBadge.querySelector('.live-dot').parentElement.lastChild.textContent = on ? ' LIVE' : ' OFFLINE';
            glowOrb.classList.toggle('active', on);
            vizIdle.style.opacity = on ? '0' : '1';
            statBitrate.textContent = on ? '192 kbps' : '—';
            statStatus.textContent  = on ? 'Streaming' : 'Idle';
            statStatus.classList.toggle('acid', on);
            if (on) {
                if (animId) cancelAnimationFrame(animId);
                drawLoop();
                if (nowTimer) clearInterval(nowTimer);
                refreshNowPlaying();
                nowTimer = setInterval(refreshNowPlaying, 2000);
            } else {
                if (animId) cancelAnimationFrame(animId);
                animId = null;
                if (nowTimer) clearInterval(nowTimer);
                nowTimer = null;
                nowTrack.textContent = '—';
                nextTrack.textContent = '—';
                nowMeta.textContent = '—';
                nextMeta.textContent = '—';
                elapsedTime.textContent = '0:00';
                durationTime.textContent = '0:00';
                trackProgress.style.width = '0%';
                mixTimer.textContent = '—';
                queueSize.textContent = '—';
                queueList.innerHTML = '<li><span>01</span>—</li>';
                ctx.clearRect(0, 0, canvas.width / (window.devicePixelRatio||1), canvas.height / (window.devicePixelRatio||1));
                meterFill.style.width = '0%';
                meterVal.textContent = '–';
                statPeak.textContent = '—';
                statFreq.textContent = '—';
            }
        }

        // ── Draw loop ───────────────────────────────────────────────
        function paintVisualizerBackground(W, H) {
            ctx.clearRect(0, 0, W, H);
            ctx.fillStyle = '#05050b';
            ctx.fillRect(0, 0, W, H);
            ctx.strokeStyle = 'rgba(184,156,255,0.07)';
            ctx.lineWidth = 1;
            const grid = 48;
            for (let x = grid; x < W; x += grid) {
                ctx.beginPath();
                ctx.moveTo(x, 0);
                ctx.lineTo(x, H);
                ctx.stroke();
            }
            for (let y = grid; y < H; y += grid) {
                ctx.beginPath();
                ctx.moveTo(0, y);
                ctx.lineTo(W, y);
                ctx.stroke();
            }
        }

        function drawWaveform(W, H) {
            analyser.getByteTimeDomainData(timeDataArray);
            paintVisualizerBackground(W, H);

            const gradient = ctx.createLinearGradient(0, 0, W, 0);
            gradient.addColorStop(0, '#d8ff2f');
            gradient.addColorStop(0.55, '#b89cff');
            gradient.addColorStop(1, '#ff4fd8');
            ctx.strokeStyle = gradient;
            ctx.lineWidth = 3;
            ctx.lineJoin = 'round';
            ctx.shadowColor = 'rgba(216,255,47,0.42)';
            ctx.shadowBlur = 12;
            ctx.beginPath();
            for (let i = 0; i < timeDataArray.length; i++) {
                const x = (i / (timeDataArray.length - 1)) * W;
                const amplitude = (timeDataArray[i] - 128) / 128;
                const y = (H / 2) + amplitude * H * 0.34;
                if (i === 0) ctx.moveTo(x, y);
                else ctx.lineTo(x, y);
            }
            ctx.stroke();
            ctx.shadowBlur = 0;
            ctx.strokeStyle = 'rgba(255,255,255,0.10)';
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(0, H / 2);
            ctx.lineTo(W, H / 2);
            ctx.stroke();
        }

        function drawRadial(W, H) {
            paintVisualizerBackground(W, H);
            const bars = 120;
            const step = Math.max(1, Math.floor(bufLen / bars));
            const cx = W / 2;
            const cy = H / 2;
            const minSide = Math.min(W, H);
            const baseRadius = minSide * 0.18;
            let total = 0;

            ctx.lineCap = 'round';
            for (let i = 0; i < bars; i++) {
                let value = 0;
                for (let j = 0; j < step; j++) value += dataArray[Math.min(bufLen - 1, i * step + j)];
                value /= step;
                total += value;
                const norm = Math.pow(value / 255, 0.72);
                const angle = (i / bars) * Math.PI * 2 - Math.PI / 2;
                const outerRadius = baseRadius + 4 + norm * minSide * 0.28;
                const x1 = cx + Math.cos(angle) * baseRadius;
                const y1 = cy + Math.sin(angle) * baseRadius;
                const x2 = cx + Math.cos(angle) * outerRadius;
                const y2 = cy + Math.sin(angle) * outerRadius;
                const t = i / bars;
                const r = Math.round(216 + t * 39);
                const g = Math.round(255 - t * 176);
                const b = Math.round(47 + t * 169);
                ctx.strokeStyle = `rgba(${r},${g},${b},${0.42 + norm * 0.58})`;
                ctx.lineWidth = 2 + norm * 3;
                ctx.beginPath();
                ctx.moveTo(x1, y1);
                ctx.lineTo(x2, y2);
                ctx.stroke();
            }

            const pulse = (total / bars / 255) * minSide * 0.045;
            const coreGradient = ctx.createRadialGradient(cx, cy, 0, cx, cy, baseRadius + pulse);
            coreGradient.addColorStop(0, 'rgba(216,255,47,0.20)');
            coreGradient.addColorStop(0.65, 'rgba(123,60,255,0.16)');
            coreGradient.addColorStop(1, 'rgba(123,60,255,0)');
            ctx.fillStyle = coreGradient;
            ctx.beginPath();
            ctx.arc(cx, cy, baseRadius + pulse, 0, Math.PI * 2);
            ctx.fill();
            ctx.strokeStyle = 'rgba(216,255,47,0.34)';
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.arc(cx, cy, baseRadius, 0, Math.PI * 2);
            ctx.stroke();
            ctx.lineCap = 'butt';
        }

        function drawLoop() {
            animId = requestAnimationFrame(drawLoop);
            if (!analyser) return;

            analyser.getByteFrequencyData(dataArray);

            const W = canvas.width  / (window.devicePixelRatio || 1);
            const H = canvas.height / (window.devicePixelRatio || 1);

            ctx.clearRect(0, 0, W, H);
            ctx.fillStyle = '#05050b';
            ctx.fillRect(0, 0, W, H);
            ctx.strokeStyle = 'rgba(200,255,0,0.12)';
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(0, H / 2);
            ctx.lineTo(W, H / 2);
            ctx.stroke();

            const bars    = 72;
            const step    = Math.floor(bufLen / bars);
            const gap     = 3;
            const barW    = (W / bars) - gap;

            let sumEnergy = 0;
            let dominantBin = 0, dominantVal = 0;

            for (let i = 0; i < bars; i++) {
                // Average a small bucket of frequency bins per bar
                let val = 0;
                for (let j = 0; j < step; j++) {
                    val += dataArray[i * step + j];
                }
                val /= step;
                sumEnergy += val;

                if (val > dominantVal) { dominantVal = val; dominantBin = i; }

                const norm = val / 255;
                const shaped = Math.pow(norm, 0.72);
                const barH = Math.max(2, shaped * H * 0.42);
                const x    = i * (barW + gap);
                const yTop = (H / 2) - barH;
                const yBottom = H / 2;

                // Color: acid yellow → hot pink based on frequency position
                const t   = i / bars;
                const r   = Math.round(200 - t * 145);   // 200→55
                const g   = Math.round(255 - t * 210);   // 255→45
                const b   = Math.round(0   + t * 107);   // 0→107
                const alpha = 0.6 + norm * 0.4;

                ctx.fillStyle = `rgba(${r},${g},${b},${alpha})`;
                ctx.beginPath();
                ctx.roundRect(x, yTop, barW, barH, [2, 2, 0, 0]);
                ctx.fill();
                ctx.beginPath();
                ctx.roundRect(x, yBottom, barW, barH * 0.72, [0, 0, 2, 2]);
                ctx.fill();

                // Glow on tall bars
                if (norm > 0.6) {
                    ctx.shadowColor = `rgba(${r},${g},${b},0.6)`;
                    ctx.shadowBlur  = 8;
                    ctx.fill();
                    ctx.shadowBlur  = 0;
                }
            }

            // ── Level meter ────────────────────────────────────────
            if (vizMode === 'wave') {
                drawWaveform(W, H);
            } else if (vizMode === 'radial') {
                drawRadial(W, H);
            }

            const avgEnergy = sumEnergy / bars;
            const levelPct  = Math.min(100, (avgEnergy / 255) * 100 * 2.2);
            meterFill.style.width = levelPct.toFixed(1) + '%';

            // dB approximation
            const db = avgEnergy > 0
                ? (20 * Math.log10(avgEnergy / 255)).toFixed(1)
                : '-∞';
            meterVal.textContent = db + ' dB';

            // Peak hold (500ms)
            if (avgEnergy > peakHold) {
                peakHold  = avgEnergy;
                peakTimer = Date.now();
            } else if (Date.now() - peakTimer > 500) {
                peakHold *= 0.95;
            }
            const peakDb = peakHold > 0
                ? (20 * Math.log10(peakHold / 255)).toFixed(1)
                : '—';
            statPeak.textContent = peakDb + ' dB';
            statPeak.classList.toggle('acid', parseFloat(peakDb) > -12);

            // Dominant freq band label
            const freqLabels = ['SUB','BASS','LOW-MID','MID','HI-MID','PRES','AIR','BRILLIANCE'];
            const bandIdx    = Math.floor((dominantBin / bars) * freqLabels.length);
            statFreq.textContent = freqLabels[Math.min(bandIdx, freqLabels.length - 1)];
        }

        // Track actual playback progress
        audio.addEventListener('timeupdate', () => {
            lastProgress = Date.now();
        });

        function safeReconnect(delay = 1200) {
            if (!isPlaying) return;
            if (Date.now() - lastProgress < 4000) return; // avoid false stalls
            statStatus.textContent = 'Reconnecting…';
            setTimeout(() => {
                startStream();
            }, delay);
        }

        // ── Reconnect on stall (guarded) ───────────────────────────
        audio.addEventListener('stalled', () => safeReconnect(1200));
        audio.addEventListener('error',   () => safeReconnect(1500));
    })();
    </script>
</body>
</html>
"""

@app.get("/")
async def get_index():
    return HTMLResponse(content=HTML_CONTENT)


def _audio_files_for_genre(genre: str = "ALL"):
    safe_genre = (genre or "ALL").strip()
    if safe_genre.upper() == "ALL":
        safe_genre = "ALL"
        pattern = os.path.join("downloads", "**", "*")
    else:
        safe_genre = os.path.basename(safe_genre)
        pattern = os.path.join("downloads", safe_genre, "**", "*")

    cache_key = safe_genre.casefold()
    now = time.monotonic()
    cached = LIBRARY_FILE_CACHE.get(cache_key)
    if cached and cached[0] > now:
        return list(cached[1])

    files = [
        path for path in glob.glob(pattern, recursive=True)
        if os.path.isfile(path) and path.lower().endswith(AUDIO_EXTENSIONS)
    ]
    files = sorted(files)
    LIBRARY_FILE_CACHE[cache_key] = (now + LIBRARY_CACHE_TTL_SEC, tuple(files))
    return files


def _track_title(path: str) -> str:
    name = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"^\d+\.\s*", "", name).strip() or name


def _duration_seconds(path: str) -> float:
    abs_path = os.path.abspath(path)
    if abs_path in DURATION_CACHE:
        return DURATION_CACHE[abs_path]

    duration = 0.0
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(abs_path)
        duration = float(getattr(getattr(audio, "info", None), "length", 0.0))
    except Exception:
        duration = 0.0

    if duration > 0:
        DURATION_CACHE[abs_path] = duration
        return duration

    try:
        proc = subprocess.run(
            [
                get_ffmpeg_exe(),
                "-hide_banner",
                "-nostdin",
                "-threads",
                "1",
                "-i",
                abs_path,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            creationflags=_mix_creation_flags(),
        )
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
        if match:
            hours, minutes, seconds = match.groups()
            duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except Exception:
        pass

    DURATION_CACHE[abs_path] = max(1.0, duration or 180.0)
    return DURATION_CACHE[abs_path]


def _playlist_state(files, metadata=None):
    metadata = metadata if metadata is not None else _analyzed_track_map(files)
    return [
        float(metadata.get(path, {}).get("duration_sec") or _duration_seconds(path))
        for path in files
    ]


def _camelot_distance(key_a: str, key_b: str) -> float:
    if not key_a or not key_b or key_a == "Unknown" or key_b == "Unknown":
        return 0.5
    if key_a == key_b:
        return 0.0
    try:
        n1, l1 = int(key_a[:-1]), key_a[-1]
        n2, l2 = int(key_b[:-1]), key_b[-1]
        if n1 == n2 and l1 != l2:
            return 0.2
        diff = abs(n1 - n2)
        if l1 == l2 and (diff == 1 or diff == 11):
            return 0.2
    except Exception:
        pass
    return 1.0


def _bpm_distance(bpm_a: float, bpm_b: float) -> float:
    if bpm_a <= 0 or bpm_b <= 0:
        return 1.0
    diffs = [
        abs(bpm_a - bpm_b),
        abs((bpm_a * 2.0) - bpm_b),
        abs((bpm_a / 2.0) - bpm_b),
        abs(bpm_a - (bpm_b * 2.0)),
        abs(bpm_a - (bpm_b / 2.0)),
    ]
    return min(diffs) / max(1.0, bpm_a, bpm_b)


def _normalized_bpm(bpm: float, file_path: str) -> float:
    """Map common beat-tracker harmonics to a useful DJ tempo for DnB."""
    if bpm <= 0:
        return 0.0
    genre = os.path.basename(os.path.dirname(file_path)).lower()
    if genre not in {"dnb", "drum and bass", "drum & bass"}:
        return bpm

    candidates = [bpm * factor for factor in (2.0 / 3.0, 1.0, 4.0 / 3.0, 1.5, 2.0, 2.5)]
    plausible = [candidate for candidate in candidates if 145.0 <= candidate <= 195.0]
    return min(plausible, key=lambda candidate: abs(candidate - 174.0)) if plausible else bpm


def _analyzed_track_map(files, db_path: str = "dj_features.db"):
    if not os.path.exists(db_path):
        return {}

    wanted = {os.path.normcase(os.path.abspath(path)): path for path in files}
    if not wanted:
        return {}

    db_abs_path = os.path.abspath(db_path)
    try:
        db_mtime_ns = os.stat(db_abs_path).st_mtime_ns
    except OSError:
        return {}
    cache_key = (db_abs_path, db_mtime_ns, tuple(sorted(wanted)))
    if ANALYSIS_CACHE["key"] == cache_key:
        return ANALYSIS_CACHE["value"]

    analyzed = {}
    try:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.file_path, t.title, t.artist, t.duration_sec,
                       f.bpm, f.camelot_key, f.avg_rms_energy, f.beat_times_json
                FROM tracks t
                JOIN features f ON t.id = f.track_id
                WHERE f.auto_mix_eligible = 1
                """
            ).fetchall()
    except Exception:
        return {}

    for tid, file_path, title, artist, duration_sec, bpm, camelot_key, energy, beat_times_json in rows:
        key = os.path.normcase(os.path.abspath(file_path))
        if key in wanted:
            source_path = wanted[key]
            try:
                beat_times = json.loads(beat_times_json or "[]")
            except (TypeError, ValueError, json.JSONDecodeError):
                beat_times = []
            analyzed[source_path] = {
                "id": tid,
                "title": title,
                "artist": artist,
                "bpm": _normalized_bpm(float(bpm or 0.0), source_path),
                "analyzed_bpm": float(bpm or 0.0),
                "camelot_key": camelot_key or "Unknown",
                "energy": float(energy or 0.0),
                "duration_sec": float(duration_sec or 0.0),
                "beat_times": beat_times,
            }
    ANALYSIS_CACHE["key"] = cache_key
    ANALYSIS_CACHE["value"] = analyzed
    return analyzed


def _smart_order(files, limit=None):
    files = list(files)
    selection_limit = len(files) if limit is None else max(0, min(len(files), int(limit)))
    if selection_limit == 0:
        return [], "Shuffle", "Direct", {}

    analyzed = _analyzed_track_map(files)
    if len(analyzed) < 3:
        random.shuffle(files)
        return files[:selection_limit], "Shuffle", "Direct", analyzed

    remaining = list(analyzed.keys())
    unknown = [path for path in files if path not in analyzed]
    random.shuffle(unknown)

    current = random.choice(remaining)
    ordered = [current]
    remaining.remove(current)

    while remaining and len(ordered) < selection_limit:
        current_meta = analyzed[current]

        harmonic_candidates = [
            candidate for candidate in remaining
            if _bpm_distance(current_meta["bpm"], analyzed[candidate]["bpm"]) <= 0.06
            and _camelot_distance(current_meta["camelot_key"], analyzed[candidate]["camelot_key"]) <= 0.2
        ]
        bpm_candidates = [
            candidate for candidate in remaining
            if _bpm_distance(current_meta["bpm"], analyzed[candidate]["bpm"]) <= 0.06
        ]
        candidate_pool = harmonic_candidates or bpm_candidates or remaining

        def score(candidate):
            meta = analyzed[candidate]
            bpm_score = _bpm_distance(current_meta["bpm"], meta["bpm"])
            energy_score = abs(current_meta["energy"] - meta["energy"])
            key_score = _camelot_distance(current_meta["camelot_key"], meta["camelot_key"])
            jitter = random.random() * 0.015
            return (bpm_score * 0.48) + (energy_score * 0.30) + (key_score * 0.22) + jitter

        current = min(candidate_pool, key=score)
        ordered.append(current)
        remaining.remove(current)

    if len(ordered) < selection_limit:
        ordered.extend(unknown[: selection_limit - len(ordered)])
    return ordered, "AI Queue", "BPM/Energy", analyzed


def _transition_plan(current_meta, next_meta):
    if not current_meta or not next_meta:
        return {"name": "Direct", "fade_beats": 0, "reason": "Missing analysis"}

    bpm_gap = _bpm_distance(current_meta.get("bpm", 0.0), next_meta.get("bpm", 0.0))
    key_gap = _camelot_distance(current_meta.get("camelot_key"), next_meta.get("camelot_key"))
    energy_gap = abs(current_meta.get("energy", 0.0) - next_meta.get("energy", 0.0))

    if bpm_gap <= 0.035 and key_gap <= 0.2:
        return {
            "name": "64-beat phrase blend",
            "fade_beats": 64,
            "style": "harmonic_bass_swap",
            "reason": "BPM and key compatible",
        }
    if energy_gap >= 0.12:
        return {
            "name": "16-beat energy swap",
            "fade_beats": 16,
            "style": "energy_bass_swap",
            "reason": "Large energy change",
        }
    if bpm_gap <= 0.07:
        return {
            "name": "32-beat bass swap",
            "fade_beats": 32,
            "style": "bass_swap",
            "reason": "BPM compatible",
        }
    return {
        "name": "4-beat phrase cut",
        "fade_beats": 4,
        "style": "phrase_cut",
        "reason": "Tempo mismatch",
    }


def _mix_window_size():
    try:
        requested = int(os.environ.get("DJ_MIX_WINDOW", DEFAULT_RENDER_WINDOW))
    except (TypeError, ValueError):
        requested = DEFAULT_RENDER_WINDOW
    return max(2, min(HARD_MAX_RENDER_TRACKS, requested))


def _mix_creation_flags():
    if platform.system().lower() != "windows":
        return 0
    return (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    )


def _make_mix_launch(genre: str) -> StreamLaunch:
    audio_files = _audio_files_for_genre(genre)
    if not audio_files:
        raise RuntimeError(f"No hay audio en downloads/{genre}.")

    render_window = _mix_window_size()
    render_files, queue_mode, _, metadata = _smart_order(audio_files, limit=render_window)
    program = build_mix_program(
        render_files,
        metadata,
        _transition_plan,
        _duration_seconds,
        _track_title,
    )
    graph = build_filter_graph(
        program,
        normalize_loudness=False,
        realtime=True,
    )
    filter_script = write_filter_script(graph)
    command = build_ffmpeg_command(
        get_ffmpeg_exe(),
        program,
        filter_script,
        max_tracks=HARD_MAX_RENDER_TRACKS,
        worker_threads=2,
    )
    mode = "AI Mix" if queue_mode == "AI Queue" else "Shuffle Mix"
    return StreamLaunch(
        command=command,
        cleanup_paths=[filter_script],
        creationflags=_mix_creation_flags(),
        context={
            "genre": genre,
            "program": program,
            "mode": mode,
            "metadata": metadata,
        },
    )


def _on_mix_ready(launch: StreamLaunch):
    context = launch.context
    program = context["program"]
    first_transition = program.transitions[0] if program.transitions else None
    ACTIVE_STREAM.update(
        {
            "genre": context["genre"],
            "started_at": 0.0,
            "files": [track.path for track in program.tracks],
            "durations": [track.output_duration for track in program.tracks],
            "mode": context["mode"],
            "technique": first_transition.name if first_transition else "Direct",
            "metadata": context["metadata"],
            "program": program,
            "session_id": context["session_id"],
            "status": "Buffering",
            "error": "",
        }
    )


def _on_mix_started(launch: StreamLaunch, started_at: float):
    if ACTIVE_STREAM.get("session_id") != launch.context.get("session_id"):
        return
    ACTIVE_STREAM["started_at"] = started_at
    ACTIVE_STREAM["status"] = "Streaming"


def _on_mix_stopped(launch: StreamLaunch, error: str):
    if ACTIVE_STREAM.get("session_id") != launch.context.get("session_id"):
        return
    ACTIVE_STREAM["started_at"] = 0.0
    ACTIVE_STREAM["status"] = "Error" if error else "Idle"
    ACTIVE_STREAM["error"] = error


def _get_mix_broadcaster():
    global MIX_BROADCASTER
    if MIX_BROADCASTER is None:
        MIX_BROADCASTER = SharedFFmpegBroadcaster(
            _make_mix_launch,
            on_ready=_on_mix_ready,
            on_started=_on_mix_started,
            on_stopped=_on_mix_stopped,
        )
    return MIX_BROADCASTER


def _planned_track_payload(track, elapsed_sec=None):
    payload = {
        "title": track.title,
        "file": os.path.basename(track.path),
        "duration_sec": round(track.output_duration, 1),
        "source_duration_sec": round(track.source_duration, 1),
        "artist": track.artist,
        "bpm": round(track.effective_bpm, 1),
        "source_bpm": round(track.source_bpm, 1),
        "camelot_key": track.camelot_key,
        "energy": round(track.energy, 3),
        "deck": track.deck,
        "tempo_adjust_pct": round((track.tempo_ratio - 1.0) * 100.0, 1),
        "cue_in_sec": round(track.source_start_sec, 1),
        "mix_out_sec": round(track.source_end_sec or track.source_duration, 1),
        "phrase_beats": track.phrase_beats,
    }
    if elapsed_sec is not None:
        payload["elapsed_sec"] = round(elapsed_sec, 1)
    return payload


def _nowplaying_payload(genre: str = "ALL"):
    program = ACTIVE_STREAM.get("program")
    stream_status = ACTIVE_STREAM.get("status") or "Idle"
    if program and program.tracks and stream_status in {"Buffering", "Streaming"}:
        started_at = ACTIVE_STREAM.get("started_at") or 0.0
        elapsed = max(0.0, time.time() - started_at) if started_at else 0.0
        state = program.state_at(elapsed)
        current_index = state["current_index"]
        next_index = state["next_index"]
        current_track = program.tracks[current_index]
        next_track = program.tracks[next_index] if next_index is not None else None
        transition = state.get("transition")
        upcoming = [
            _planned_track_payload(program.tracks[index])
            for index in range(current_index + 1, min(len(program.tracks), current_index + 4))
        ]
        return {
            "genre": ACTIVE_STREAM.get("genre") or genre,
            "mode": ACTIVE_STREAM.get("mode") or "AI Mix",
            "technique": transition.get("name", "Direct") if transition else "Direct",
            "transition": transition,
            "phase": state["phase"],
            "stream_status": stream_status,
            "active_deck": state["active_deck"],
            "incoming_deck": state["incoming_deck"],
            "queue_size": len(program.tracks),
            "remaining_sec": round(state["remaining_sec"], 1),
            "current": _planned_track_payload(current_track, state["current_elapsed_sec"]),
            "next": _planned_track_payload(next_track) if next_track else None,
            "upcoming": upcoming,
        }

    has_active_stream = bool(ACTIVE_STREAM.get("started_at") and ACTIVE_STREAM.get("files"))
    files = ACTIVE_STREAM.get("files") if has_active_stream else _audio_files_for_genre(genre)
    if not files:
        return {
            "genre": genre,
            "mode": ACTIVE_STREAM.get("mode") or "Shuffle",
            "technique": ACTIVE_STREAM.get("technique") or "Direct",
            "current": None,
            "next": None,
            "upcoming": [],
            "queue_size": 0,
            "remaining_sec": 0,
        }

    metadata = ACTIVE_STREAM.get("metadata") or _analyzed_track_map(files)
    durations = ACTIVE_STREAM.get("durations") or _playlist_state(files, metadata)
    started_at = ACTIVE_STREAM.get("started_at") or time.time()
    total = sum(durations) or 1.0
    elapsed = (time.time() - started_at) % total

    cursor = 0.0
    current_index = 0
    for index, duration in enumerate(durations):
        if cursor <= elapsed < cursor + duration:
            current_index = index
            break
        cursor += duration

    next_index = (current_index + 1) % len(files)
    current_elapsed = max(0.0, elapsed - cursor)
    remaining_sec = max(0.0, durations[current_index] - current_elapsed)
    current_meta = metadata.get(files[current_index], {})
    next_meta = metadata.get(files[next_index], {})
    transition = _transition_plan(current_meta, next_meta)
    upcoming = []
    for offset in range(1, min(4, len(files))):
        idx = (current_index + offset) % len(files)
        upcoming.append({
            "title": _track_title(files[idx]),
            "file": os.path.basename(files[idx]),
            "duration_sec": round(durations[idx], 1),
            "artist": metadata.get(files[idx], {}).get("artist", "Unknown Artist"),
            "bpm": round(metadata.get(files[idx], {}).get("bpm", 0.0), 1),
            "camelot_key": metadata.get(files[idx], {}).get("camelot_key", "Unknown"),
        })

    return {
        "genre": ACTIVE_STREAM.get("genre") if has_active_stream else genre,
        "mode": ACTIVE_STREAM.get("mode") or "Shuffle",
        "technique": transition["name"],
        "transition": transition,
        "queue_size": len(files),
        "remaining_sec": round(remaining_sec, 1),
        "current": {
            "title": _track_title(files[current_index]),
            "file": os.path.basename(files[current_index]),
            "elapsed_sec": round(current_elapsed, 1),
            "duration_sec": round(durations[current_index], 1),
            "artist": current_meta.get("artist", "Unknown Artist"),
            "bpm": round(current_meta.get("bpm", 0.0), 1),
            "camelot_key": current_meta.get("camelot_key", "Unknown"),
            "energy": round(current_meta.get("energy", 0.0), 3),
        },
        "next": {
            "title": _track_title(files[next_index]),
            "file": os.path.basename(files[next_index]),
            "duration_sec": round(durations[next_index], 1),
            "artist": next_meta.get("artist", "Unknown Artist"),
            "bpm": round(next_meta.get("bpm", 0.0), 1),
            "camelot_key": next_meta.get("camelot_key", "Unknown"),
            "energy": round(next_meta.get("energy", 0.0), 3),
        },
        "upcoming": upcoming,
    }


def _available_genres():
    genres = []
    downloads_dir = "downloads"
    if os.path.isdir(downloads_dir):
        for name in sorted(os.listdir(downloads_dir)):
            path = os.path.join(downloads_dir, name)
            if os.path.isdir(path) and _audio_files_for_genre(name):
                genres.append(name)

    if _audio_files_for_genre("ALL"):
        return ["ALL"] + genres
    return genres or ["ALL"]


@app.get("/genres")
async def get_genres():
    return {"genres": _available_genres()}


@app.get("/nowplaying")
async def get_nowplaying(genre: str = "ALL"):
    return _nowplaying_payload(genre)


async def stream_local_files(genre: str = "ALL"):
    stream = await _get_mix_broadcaster().subscribe(genre)

    return StreamingResponse(
        stream,
        media_type="audio/mpeg",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive"
        }
    )


@app.on_event("shutdown")
async def shutdown_mix_broadcaster():
    if MIX_BROADCASTER is not None:
        await MIX_BROADCASTER.close()


@app.get("/stream")
async def stream_audio(genre: str = "ALL"):
    """Stream the bounded local mix on Windows or a JACK capture on Linux."""
    stream_mode = os.environ.get("DJ_STREAM_MODE", "auto").lower()
    if stream_mode == "files" or (stream_mode == "auto" and platform.system().lower() == "windows"):
        return await stream_local_files(genre)

    import uuid
    client_name = f"dj_{uuid.uuid4().hex[:4]}"
    cmd = [
        get_ffmpeg_exe(),
        "-f", "jack",
        "-i", client_name,
        "-acodec", "libvorbis",      # OGG/Vorbis
        "-ab", "160k",
        "-f", "ogg",
        "-fflags", "nobuffer",
        "-flags", "low_delay",
        "-flush_packets", "1",
        "-max_delay", "0",
        "-analyzeduration", "0",
        "-probesize", "32",
        "-"
    ]

    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    # Connect the SuperCollider JACK outputs after FFmpeg creates its inputs.
    async def connect_jack():
        await asyncio.sleep(1.0)
        await asyncio.create_subprocess_exec("jack_connect", "SuperCollider:out_1", f"{client_name}:input_1")
        await asyncio.create_subprocess_exec("jack_connect", "SuperCollider:out_2", f"{client_name}:input_2")

    asyncio.create_task(connect_jack())

    async def generate():
        try:
            while True:
                data = await process.stdout.read(4096)
                if not data:
                    break
                yield data
        except asyncio.CancelledError:
            pass
        finally:
            try:
                process.terminate()
                await process.wait()
            except Exception:
                pass

    return StreamingResponse(
        generate(),
        media_type="audio/ogg",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive"
        }
    )

def _server_port() -> int:
    try:
        port = int(os.environ.get("DJ_PORT", "8080"))
    except (TypeError, ValueError):
        return 8080
    return port if 1 <= port <= 65535 else 8080


def main() -> None:
    default_host = os.environ.get("DJ_HOST", "127.0.0.1").strip() or "127.0.0.1"
    parser = argparse.ArgumentParser(description="Run the local Pulse Deck web player.")
    parser.add_argument("--host", default=default_host, help="Listen address")
    parser.add_argument("--port", type=int, default=_server_port(), help="Listen port")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    print(f"Pulse Deck -> http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
