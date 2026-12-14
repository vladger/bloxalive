#!/usr/bin/env python3
"""
Bloxels Builder Legacy Replacement Server
Implements the REST API (/v2/*), Asset Upload/Hydration (/uploadZip, /uploadCover, /uploadScreenshot),
Infinity Wall Socket.IO WebSocket (/socket.io/), Cloud Sync (/s3/*), and Reports.
"""
import argparse
import asyncio
import datetime
import hashlib
import io
import json
import logging
import os
import random
import sqlite3
import sys
import urllib.parse
import uuid
import zipfile
from pathlib import Path

from aiohttp import WSMsgType, web
from seed_data import make_blank_board_json, seed_database

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
COVERS_DIR = UPLOADS_DIR / "covers"
SCREENSHOTS_DIR = UPLOADS_DIR / "screenshots"
CLOUD_DIR = DATA_DIR / "cloud"
DB_PATH = DATA_DIR / "bloxels.db"

for d in (DATA_DIR, UPLOADS_DIR, COVERS_DIR, SCREENSHOTS_DIR, CLOUD_DIR):
    d.mkdir(parents=True, exist_ok=True)


def init_db() -> sqlite3.Connection:
    db = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY,
            user_name TEXT UNIQUE NOT NULL,
            user_email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            login_token TEXT NOT NULL,
            user_avatar TEXT NOT NULL,
            coins INTEGER DEFAULT 0,
            gem_bool TEXT DEFAULT '',
            featured_bool TEXT DEFAULT '',
            spend_bool_v2 TEXT DEFAULT '',
            user_status TEXT DEFAULT 'active',
            user_role INTEGER DEFAULT 1,
            parent_email TEXT DEFAULT '',
            verify_code TEXT DEFAULT '',
            is_of_age INTEGER DEFAULT 1,
            completed INTEGER DEFAULT 1,
            edu_account INTEGER DEFAULT 0,
            owns_board INTEGER DEFAULT 0,
            published_squares TEXT DEFAULT '[]',
            owned_squares TEXT DEFAULT '[]',
            following TEXT DEFAULT '[]',
            followers TEXT DEFAULT '[]',
            likes TEXT DEFAULT '[]',
            downloads TEXT DEFAULT '[]',
            devices TEXT DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            project_type TEXT NOT NULL,
            title TEXT DEFAULT '',
            owner TEXT DEFAULT '',
            raw_json TEXT NOT NULL,
            hydrated_json TEXT NOT NULL,
            play_counter INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS squares (
            id TEXT PRIMARY KEY,
            x INTEGER NOT NULL,
            y INTEGER NOT NULL,
            owner TEXT DEFAULT '',
            publisher TEXT DEFAULT '',
            project_id TEXT NOT NULL,
            square_class TEXT NOT NULL,
            texture TEXT DEFAULT '',
            title TEXT DEFAULT '',
            associated_game TEXT DEFAULT '{}',
            views INTEGER DEFAULT 0,
            likes TEXT DEFAULT '[]',
            downloads TEXT DEFAULT '[]',
            status INTEGER DEFAULT 0,
            earnings INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(x, y)
        );

        CREATE TABLE IF NOT EXISTS news (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            image_url TEXT DEFAULT '',
            interactive TEXT DEFAULT '',
            type INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS avatars (
            project_id TEXT PRIMARY KEY
        );

        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    db.execute("UPDATE accounts SET user_status = 'active' WHERE user_status = 'approved'")
    db.execute("UPDATE accounts SET user_status = 'unverified' WHERE user_status = 'pending'")
    db.commit()
    seed_database(db, covers_dir=COVERS_DIR)
    return db


DB = init_db()
# Map active websocket -> {"ws": WebSocketResponse, "sid": str, "user_id": str|None, "center": (int, int)}
CLIENTS: dict[str, dict] = {}


def hash_pw(pw: str) -> str:
    return hashlib.sha256(pw.encode("utf-8")).hexdigest()


def public_base_url(request: web.Request) -> str:
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme)
    host = request.headers.get("X-Forwarded-Host", request.host)
    return f"{scheme}://{host}"


def resolve_media_url(request: web.Request, url: str) -> str:
    if url and url.startswith("/"):
        return f"{public_base_url(request)}{url}"
    return url


def hydrate_project_json(data: dict, sub_assets: dict[str, dict], project_type: str, server_id: str) -> dict:
    """
    Recursively inline referenced sub-asset JSONs from upload.zip so that
    /v2/fast-game/<id>, /v2/fullcharacter/<id>, /v2/animations/<id>?populate=boards,
    and /v2/fullmegaboard/<id> match what Bloxel* FromReader(..., fromServer=true) expects.
    """
    out = dict(data)
    out["_id"] = server_id

    def resolve_ref(val):
        if isinstance(val, str) and val in sub_assets:
            return hydrate_project_json(sub_assets[val], sub_assets, "Sub", val)
        return val

    if "boards" in out and isinstance(out["boards"], list):
        out["boards"] = [resolve_ref(b) for b in out["boards"]]
    elif "boards" in out and isinstance(out["boards"], dict):
        out["boards"] = {k: resolve_ref(v) for k, v in out["boards"].items()}

    if "animations" in out and isinstance(out["animations"], list):
        out["animations"] = [resolve_ref(a) for a in out["animations"]]

    if "levels" in out and isinstance(out["levels"], list):
        out["levels"] = [resolve_ref(lv) for lv in out["levels"]]

    for key in ("cover", "coverBoard", "background", "character", "hero"):
        if key in out:
            out[key] = resolve_ref(out[key])

    for list_key in ("characters", "brains", "enemies", "npcs", "powerups"):
        if list_key in out and isinstance(out[list_key], list):
            out[list_key] = [resolve_ref(x) for x in out[list_key]]

    return out


def _to_grid_loc_obj(val) -> dict:
    if isinstance(val, dict):
        return {"c": int(val.get("c", 0)), "r": int(val.get("r", 0))}
    if isinstance(val, list) and len(val) >= 2:
        return {"c": int(val[0]), "r": int(val[1])}
    return {"c": 0, "r": 0}


def _build_slim_level(lv_raw: dict, default_loc: dict) -> dict:
    lv_id = str(lv_raw.get("id") or lv_raw.get("_id") or "")
    out: dict = {
        "id": lv_id,
        "isDirty": bool(lv_raw.get("isDirty", False)),
        "builtWithVersion": int(lv_raw.get("builtWithVersion", 1)),
    }
    wf = lv_raw.get("wireframe")
    if isinstance(wf, dict):
        wf = wf.get("_id") or wf.get("id")
    if isinstance(wf, str) and wf and wf != "NULL":
        out["wireframe"] = wf

    out["boards"] = [
        {
            "c": int(b.get("c", 0)),
            "r": int(b.get("r", 0)),
            "board": str(b.get("board") or b.get("id") or ""),
        }
        for b in lv_raw.get("boards", [])
        if isinstance(b, dict)
    ]
    out["backgroundTiles"] = [
        {
            "c": int(b.get("c", 0)),
            "r": int(b.get("r", 0)),
            "board": str(b.get("board") or b.get("id") or ""),
        }
        for b in lv_raw.get("backgroundTiles", [])
        if isinstance(b, dict)
    ]
    out["animations"] = [
        {
            "c": int(a.get("c", 0)),
            "r": int(a.get("r", 0)),
            "animation": str(a.get("animation") or a.get("id") or ""),
        }
        for a in lv_raw.get("animations", [])
        if isinstance(a, dict)
    ]
    out["brains"] = [
        {
            "c": int(br.get("c", 0)),
            "r": int(br.get("r", 0)),
            "brain": str(br.get("brain") or br.get("id") or ""),
        }
        for br in lv_raw.get("brains", [])
        if isinstance(br, dict)
    ]
    out["enemyTypes"] = lv_raw.get("enemyTypes", [])
    out["powerups"] = lv_raw.get("powerups", [])
    out["npcTextBlocks"] = lv_raw.get("npcTextBlocks", [])
    # location MUST be last: BloxelLevel.FromReaderSlim returns immediately after ParseLocation
    out["location"] = _to_grid_loc_obj(lv_raw.get("location") or default_loc)
    return out


def _build_slim_character(char_raw: dict) -> dict:
    anims = []
    for a in char_raw.get("animations", []):
        if isinstance(a, str):
            anims.append(a)
        elif isinstance(a, dict):
            anims.append(str(a.get("_id") or a.get("id") or ""))
    # boundingRect MUST be last: BloxelCharacter.FromReaderSlim returns immediately after ParseBoundingRect
    return {
        "id": str(char_raw.get("id") or char_raw.get("_id") or ""),
        "title": char_raw.get("title", ""),
        "tags": char_raw.get("tags", []),
        "owner": char_raw.get("owner", ""),
        "characterJumpHeight": float(char_raw.get("characterJumpHeight", 0)),
        "characterInertia": float(char_raw.get("characterInertia", 0)),
        "characterRunSpeed": float(char_raw.get("characterRunSpeed", 0)),
        "characterGravity": float(char_raw.get("characterGravity", 0)),
        "doubleJump": bool(char_raw.get("doubleJump", False)),
        "isDirty": bool(char_raw.get("isDirty", False)),
        "builtWithVersion": int(char_raw.get("builtWithVersion", 1)),
        "animations": anims,
        "boundingRect": char_raw.get("boundingRect", [0, 0, 13, 13]),
    }


def _build_slim_megaboard(mb_raw: dict) -> dict:
    # boards MUST be last: BloxelMegaBoard.FromReaderSlim breaks out of loop on "boards"
    return {
        "id": str(mb_raw.get("id") or mb_raw.get("_id") or ""),
        "title": mb_raw.get("title", ""),
        "owner": mb_raw.get("owner", ""),
        "isDirty": bool(mb_raw.get("isDirty", False)),
        "builtWithVersion": int(mb_raw.get("builtWithVersion", 1)),
        "boards": [
            {
                "c": int(b.get("c", 0)),
                "r": int(b.get("r", 0)),
                "board": str(b.get("board") or b.get("id") or ""),
            }
            for b in mb_raw.get("boards", [])
            if isinstance(b, dict)
        ],
    }


def hydrate_game_slim(
    top_json: dict,
    sub_assets: dict[str, dict],
    board_lookup: list[dict],
    anim_lookup: list[dict],
    brain_lookup: list[dict],
    server_id: str,
) -> dict:
    hs = top_json.get("heroStartPosition") or {}
    ge = top_json.get("gameEndPosition") or {}
    zero_guid = "00000000-0000-0000-0000-000000000000"

    structure: dict = {
        "_id": server_id,
        "id": str(top_json.get("id") or server_id),
        "title": top_json.get("title") or "Untitled",
        "owner": top_json.get("owner", ""),
        "musicChoice": int(top_json.get("musicChoice", 0)),
        "cameraMode": int(top_json.get("cameraMode", 0)),
        "gravityOn": bool(top_json.get("gravityOn", True)),
        "tags": top_json.get("tags", []),
        "isDirty": bool(top_json.get("isDirty", False)),
        "ugcApproved": True,
        "heroStartPosition": {
            "levelID": str(hs.get("levelID") or zero_guid),
            "gridlocation": _to_grid_loc_obj(hs.get("gridlocation") or hs.get("gridLocation")),
        },
        "gameEndPosition": {
            "levelID": str(ge.get("levelID") or zero_guid),
            "gridLocation": _to_grid_loc_obj(ge.get("gridLocation") or ge.get("gridlocation")),
        },
    }

    cov = top_json.get("cover")
    if isinstance(cov, dict):
        cov = cov.get("_id") or cov.get("id")
    if isinstance(cov, str) and cov and cov != "NULL":
        structure["cover"] = cov

    hero_ref = top_json.get("character") or top_json.get("hero")
    if isinstance(hero_ref, str) and hero_ref not in ("", "NULL") and hero_ref in sub_assets:
        structure["character"] = _build_slim_character(sub_assets[hero_ref])
    elif isinstance(hero_ref, dict):
        structure["character"] = _build_slim_character(hero_ref)

    bg_ref = top_json.get("background")
    if isinstance(bg_ref, str) and bg_ref not in ("", "NULL") and bg_ref in sub_assets:
        structure["background"] = _build_slim_megaboard(sub_assets[bg_ref])
    elif isinstance(bg_ref, dict):
        structure["background"] = _build_slim_megaboard(bg_ref)

    slim_levels = []
    for lv_entry in top_json.get("levels", []):
        if not isinstance(lv_entry, dict):
            continue
        c = int(lv_entry.get("c", 0))
        r = int(lv_entry.get("r", 0))
        if isinstance(lv_entry.get("level"), dict):
            lv_raw = lv_entry["level"]
        else:
            lv_id = str(lv_entry.get("id") or "")
            lv_raw = sub_assets.get(lv_id, {"id": lv_id})
        slim_levels.append({"c": c, "r": r, "level": _build_slim_level(lv_raw, {"c": c, "r": r})})
    structure["levels"] = slim_levels

    # structure MUST be last: BloxelGame.FromReaderSlim returns immediately after FinalizeSlimParsing
    return {
        "boardLookup": board_lookup,
        "animationLookup": anim_lookup,
        "brainLookup": brain_lookup,
        "structure": structure,
    }


def format_account(row: sqlite3.Row, populate_avatar: bool = True, select_fields: str | None = None) -> dict:
    avatar_id = row["user_avatar"]
    avatar_obj: dict | str = avatar_id
    if populate_avatar:
        proj_row = DB.execute("SELECT hydrated_json FROM projects WHERE id = ?", (avatar_id,)).fetchone()
        if proj_row:
            avatar_obj = json.loads(proj_row["hydrated_json"])
        else:
            avatar_obj = make_blank_board_json(avatar_id, "Avatar")

    obj = {
        "_id": row["id"],
        "userName": row["user_name"],
        "userEmail": row["user_email"],
        "userAvatar": avatar_obj,
        "userToken": row["login_token"],
        "loginToken": row["login_token"],
        "createdAt": row["created_at"],
        "publishedSquares": json.loads(row["published_squares"]),
        "devices": json.loads(row["devices"]),
        "squares": json.loads(row["owned_squares"]),
        "following": json.loads(row["following"]),
        "followers": json.loads(row["followers"]),
        "coins": row["coins"],
        "spendBoolv2": row["spend_bool_v2"],
        "gemBool": row["gem_bool"],
        "featuredBool": row["featured_bool"],
        "userStatus": row["user_status"],
        "userRole": row["user_role"],
        "likes": json.loads(row["likes"]),
        "downloads": json.loads(row["downloads"]),
        "parentEmail": row["parent_email"],
        "verifyCode": row["verify_code"],
        "isOfAge": bool(row["is_of_age"]),
        "completed": bool(row["completed"]),
        "eduAccount": row["edu_account"],
        "ownsBoard": bool(row["owns_board"]),
    }
    if select_fields:
        allowed = set(select_fields.split()) | {"_id"}
        obj = {k: v for k, v in obj.items() if k in allowed}
    return obj


def format_square(row: sqlite3.Row) -> dict:
    return {
        "_id": row["id"],
        "id": row["id"],
        "squareId": row["id"],
        "coordinate": [row["x"], row["y"]],
        "owner": row["owner"],
        "publisher": row["publisher"],
        "projectID": row["project_id"],
        "squareClass": row["square_class"],
        "texture": row["texture"],
        "createdAt": row["created_at"],
        "moderated": True,
        "moderator": "community",
        "associatedData": {
            "title": row["title"],
            "game": json.loads(row["associated_game"]) if row["associated_game"] else {},
        },
        "views": row["views"],
        "likes": json.loads(row["likes"]),
        "downloads": json.loads(row["downloads"]),
        "status": row["status"],
        "earnings": row["earnings"],
    }


def query_squares_near(cx: int, cy: int, radius: int = 12, base_url: str | None = None) -> list[dict]:
    rows = DB.execute(
        "SELECT * FROM squares WHERE x BETWEEN ? AND ? AND y BETWEEN ? AND ?",
        (cx - radius, cx + radius, cy - radius, cy + radius),
    ).fetchall()
    items = []
    for r in rows:
        sq = format_square(r)
        if base_url and isinstance(sq.get("texture"), str) and sq["texture"].startswith("/"):
            sq["texture"] = f"{base_url}{sq['texture']}"
        items.append(sq)
    return items


# ---------------------------------------------------------------------------
# Engine.IO / Socket.IO WebSocket Handler
# ---------------------------------------------------------------------------

async def emit_sio(ws: web.WebSocketResponse, event: str, payload):
    if ws.closed:
        return
    frame = "42" + json.dumps([event, payload], separators=(",", ":"))
    try:
        await ws.send_str(frame)
    except Exception:
        pass


async def broadcast_squares_to_viewers(x: int, y: int):
    for client in list(CLIENTS.values()):
        cx, cy = client["center"]
        if abs(cx - x) <= 15 and abs(cy - y) <= 15:
            await emit_sio(
                client["ws"],
                "square update",
                {"squares": query_squares_near(cx, cy, base_url=client.get("base_url"))},
            )


async def handle_sio_event(sid: str, event: str, data):
    print(f"[WS <-] sid={sid[:8]} event={event!r} data={data}", flush=True)
    client = CLIENTS.get(sid)
    if not client:
        return
    ws = client["ws"]

    if event == "versionUpdate":
        # Accept all legacy client versions (do not emit versionDenied)
        await emit_sio(ws, "status", {"ok": True})

    elif event == "tempLogin":
        if isinstance(data, dict) and "id" in data:
            client["user_id"] = data["id"]

    elif event == "coordinate update":
        if isinstance(data, list) and len(data) >= 2:
            cx, cy = int(data[0]), int(data[1])
            client["center"] = (cx, cy)
            await emit_sio(ws, "square update", {"squares": query_squares_near(cx, cy, base_url=client.get("base_url"))})

    elif event == "take square":
        # Format: "x|y,s3ImageUrl,projectType,projectID,owner"
        if isinstance(data, str):
            parts = data.split(",", 4)
            if len(parts) >= 5:
                coord_str, tex_url, proj_type, proj_id, owner = parts
                xy = coord_str.split("|")
                if len(xy) == 2:
                    x, y = int(xy[0]), int(xy[1])
                    sq_id = f"{x}|{y}"
                    proj_row = DB.execute("SELECT title FROM projects WHERE id = ?", (proj_id,)).fetchone()
                    title = proj_row["title"] if proj_row else "Untitled"
                    publisher = client.get("user_id") or owner
                    now = datetime.datetime.utcnow().isoformat() + "Z"
                    DB.execute(
                        """
                        INSERT INTO squares (id, x, y, owner, publisher, project_id, square_class, texture, title, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(x, y) DO UPDATE SET
                            owner=excluded.owner,
                            publisher=excluded.publisher,
                            project_id=excluded.project_id,
                            square_class=excluded.square_class,
                            texture=excluded.texture,
                            title=excluded.title
                        """,
                        (sq_id, x, y, owner, publisher, proj_id, proj_type, tex_url, title, now),
                    )
                    if publisher:
                        acc = DB.execute("SELECT published_squares, owned_squares FROM accounts WHERE id = ?", (publisher,)).fetchone()
                        if acc:
                            pub = json.loads(acc["published_squares"])
                            own = json.loads(acc["owned_squares"])
                            if sq_id not in pub:
                                pub.append(sq_id)
                            if sq_id not in own:
                                own.append(sq_id)
                            DB.execute(
                                "UPDATE accounts SET published_squares = ?, owned_squares = ? WHERE id = ?",
                                (json.dumps(pub), json.dumps(own), publisher),
                            )
                    DB.commit()
                    await broadcast_squares_to_viewers(x, y)

    elif event == "remove square":
        # Format: "squareServerID,squarePublisherID,squareOwnerID"
        if isinstance(data, str):
            sq_id = data.split(",", 1)[0]
            row = DB.execute("SELECT x, y FROM squares WHERE id = ?", (sq_id,)).fetchone()
            if row:
                x, y = row["x"], row["y"]
                DB.execute("DELETE FROM squares WHERE id = ?", (sq_id,))
                DB.commit()
                await broadcast_squares_to_viewers(x, y)

    elif event == "toggleLike":
        if isinstance(data, dict):
            sq_id = data.get("squareID")
            user_id = data.get("userID")
            if sq_id and user_id:
                row = DB.execute("SELECT x, y, likes FROM squares WHERE id = ?", (sq_id,)).fetchone()
                new_likes = None
                if row:
                    likes = json.loads(row["likes"])
                    if user_id in likes:
                        likes.remove(user_id)
                    else:
                        likes.append(user_id)
                    new_likes = likes
                    DB.execute("UPDATE squares SET likes = ? WHERE id = ?", (json.dumps(likes), sq_id))
                acc = DB.execute("SELECT likes FROM accounts WHERE id = ?", (user_id,)).fetchone()
                if acc:
                    u_likes = json.loads(acc["likes"])
                    if sq_id in u_likes:
                        u_likes.remove(sq_id)
                    else:
                        u_likes.append(sq_id)
                    DB.execute("UPDATE accounts SET likes = ? WHERE id = ?", (json.dumps(u_likes), user_id))
                DB.commit()
                print(f"[LIKE] square={sq_id} user={user_id} total_likes={len(new_likes) if new_likes is not None else 'missing_square'}", flush=True)
                if row:
                    await broadcast_squares_to_viewers(row["x"], row["y"])

    elif event == "viewSquare":
        if isinstance(data, dict) and data.get("squareID"):
            DB.execute("UPDATE squares SET views = views + 1 WHERE id = ?", (data["squareID"],))
            DB.commit()

    elif event == "downloadSquare":
        if isinstance(data, dict):
            sq_id = data.get("squareID")
            user_id = data.get("userID")
            cost = int(data.get("cost", 0))
            if sq_id:
                row = DB.execute("SELECT downloads, publisher, title, square_class FROM squares WHERE id = ?", (sq_id,)).fetchone()
                if row:
                    dls = json.loads(row["downloads"])
                    if user_id and user_id not in dls:
                        dls.append(user_id)
                    DB.execute(
                        "UPDATE squares SET downloads = ?, earnings = earnings + ? WHERE id = ?",
                        (json.dumps(dls), cost, sq_id),
                    )
                    if row["publisher"] and cost > 0:
                        DB.execute("UPDATE accounts SET coins = coins + ? WHERE id = ?", (cost, row["publisher"]))
                    DB.commit()

    elif event == "play game":
        if isinstance(data, str):
            game_id = data.split("|", 1)[0]
            DB.execute("UPDATE projects SET play_counter = play_counter + 1 WHERE id = ?", (game_id,))
            DB.commit()

    elif event == "update coins":
        if isinstance(data, dict) and data.get("userID"):
            DB.execute("UPDATE accounts SET coins = ? WHERE id = ?", (int(data.get("count", 0)), data["userID"]))
            DB.commit()

    elif event == "updateUserAvatar":
        if isinstance(data, str) and client.get("user_id"):
            DB.execute("UPDATE accounts SET user_avatar = ? WHERE id = ?", (data, client["user_id"]))
            DB.commit()


async def socketio_handler(request: web.Request):
    if request.headers.get("Upgrade", "").lower() != "websocket":
        # Fallback for HTTP polling probe
        sid = uuid.uuid4().hex
        payload = json.dumps({"sid": sid, "upgrades": ["websocket"], "pingInterval": 25000, "pingTimeout": 60000})
        return web.Response(text=f"0{payload}")

    ws = web.WebSocketResponse()
    await ws.prepare(request)

    sid = uuid.uuid4().hex
    CLIENTS[sid] = {"ws": ws, "sid": sid, "user_id": None, "center": (0, 0), "base_url": public_base_url(request)}

    # Send Engine.IO OPEN packet and Socket.IO CONNECT packet
    open_payload = json.dumps({"sid": sid, "upgrades": [], "pingInterval": 25000, "pingTimeout": 60000})
    await ws.send_str("0" + open_payload)
    await ws.send_str("40")

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                raw = msg.data
                if raw == "2":  # Engine.IO PING
                    await ws.send_str("3")  # Engine.IO PONG
                    await emit_sio(ws, "status", {"ok": True})
                elif raw.startswith("42"):
                    body = raw[2:]
                    # Strip optional packet id digits before '['
                    idx = body.find("[")
                    if idx != -1:
                        try:
                            arr = json.loads(body[idx:])
                            if isinstance(arr, list) and len(arr) >= 1:
                                ev_name = arr[0]
                                ev_data = arr[1] if len(arr) > 1 else None
                                await handle_sio_event(sid, ev_name, ev_data)
                        except json.JSONDecodeError:
                            pass
            elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break
    finally:
        CLIENTS.pop(sid, None)
    return ws


# ---------------------------------------------------------------------------
# HTTP REST Endpoints (/v2/*)
# ---------------------------------------------------------------------------

async def get_config(request: web.Request):
    return web.json_response({"exchangeMultiplier": 2})


async def get_yellow_hues(request: web.Request):
    return web.json_response([])


async def get_news(request: web.Request):
    rows = DB.execute("SELECT * FROM news ORDER BY created_at DESC").fetchall()
    items = [
        {
            "_id": r["id"],
            "title": r["title"],
            "body": r["body"],
            "imageURL": resolve_media_url(request, r["image_url"]),
            "interactive": r["interactive"],
            "type": r["type"],
            "createdAt": r["created_at"],
        }
        for r in rows
    ]
    return web.json_response(items)


async def get_news_by_id(request: web.Request):
    r = DB.execute("SELECT * FROM news WHERE id = ?", (request.match_info["id"],)).fetchone()
    if not r:
        return web.Response(status=404, text="Not Found")
    return web.json_response(
        {
            "_id": r["id"],
            "title": r["title"],
            "body": r["body"],
            "imageURL": resolve_media_url(request, r["image_url"]),
            "interactive": r["interactive"],
            "type": r["type"],
            "createdAt": r["created_at"],
        }
    )


async def get_avatars(request: web.Request):
    limit = int(request.query.get("limit", 5))
    rows = DB.execute("SELECT project_id FROM avatars LIMIT ?", (limit,)).fetchall()
    return web.json_response([{"projectID": r["project_id"]} for r in rows])


async def post_devices(request: web.Request):
    return web.json_response({"status": "ok"}, status=201)


async def get_accounts(request: web.Request):
    # Check existence: /v2/accounts?exists=userName&val=foo
    if "exists" in request.query:
        field = request.query["exists"]
        val = request.query.get("val", "")
        col = "user_name" if field == "userName" else "user_email"
        row = DB.execute(f"SELECT 1 FROM accounts WHERE LOWER({col}) = LOWER(?)", (val,)).fetchone()
        return web.Response(text="true" if row else "false")

    # Conditions query (login or token check)
    cond_raw = request.query.get("conditions", "{}")
    try:
        cond = json.loads(urllib.parse.unquote(cond_raw))
    except Exception:
        cond = {}

    populate = "userAvatar" in request.query.get("populate", "")

    if "userEmail" in cond and "loginToken" in cond:
        row = DB.execute(
            "SELECT * FROM accounts WHERE LOWER(user_email) = LOWER(?) AND login_token = ?",
            (cond["userEmail"], cond["loginToken"]),
        ).fetchone()
    elif "userEmail" in cond and "userPass" in cond:
        row = DB.execute(
            "SELECT * FROM accounts WHERE LOWER(user_email) = LOWER(?) AND password_hash = ?",
            (cond["userEmail"], hash_pw(cond["userPass"])),
        ).fetchone()
    elif "userName" in cond and "userPass" in cond:
        row = DB.execute(
            "SELECT * FROM accounts WHERE LOWER(user_name) = LOWER(?) AND password_hash = ?",
            (cond["userName"], hash_pw(cond["userPass"])),
        ).fetchone()
    else:
        return web.json_response([])

    if not row:
        return web.json_response([])
    return web.json_response([format_account(row, populate_avatar=populate)])


async def get_account_by_id(request: web.Request):
    acc_id = urllib.parse.unquote(request.match_info["id"])
    row = DB.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if not row:
        row = DB.execute("SELECT * FROM accounts WHERE LOWER(user_name) = LOWER(?)", (acc_id,)).fetchone()
    if not row:
        return web.Response(status=404, text="Not Found")
    populate = "userAvatar" in request.query.get("populate", "")
    select_fields = request.query.get("select")
    return web.json_response(format_account(row, populate_avatar=populate, select_fields=select_fields))


async def create_account(request: web.Request):
    body = await request.json()
    acc_id = uuid.uuid4().hex[:24]
    token = uuid.uuid4().hex
    now = datetime.datetime.utcnow().isoformat() + "Z"

    user_name = body.get("userName", f"Player_{acc_id[:6]}")
    user_email = body.get("userEmail", f"{user_name}@local.bloxels")
    user_pass = body.get("userPass", "password")
    is_of_age = bool(body.get("isOfAge", True))
    parent_email = body.get("parentEmail", "" if is_of_age else user_email)
    verify_code = f"{random.randint(100000, 999999)}"
    initial_status = "active" if is_of_age else "unverified"
    user_avatar = body.get("userAvatar", "")
    if not user_avatar:
        av_row = DB.execute("SELECT project_id FROM avatars LIMIT 1").fetchone()
        user_avatar = av_row["project_id"] if av_row else ""

    try:
        DB.execute(
            """
            INSERT INTO accounts (
                id, user_name, user_email, password_hash, login_token, user_avatar,
                coins, gem_bool, spend_bool_v2, is_of_age, owns_board, parent_email, verify_code,
                user_status, completed, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                acc_id,
                user_name,
                user_email,
                hash_pw(user_pass),
                token,
                user_avatar,
                int(body.get("coins", 0)),
                body.get("gemBool", ""),
                body.get("spendBoolv2", ""),
                1 if is_of_age else 0,
                1 if body.get("ownsBoard", False) else 0,
                parent_email,
                verify_code,
                initial_status,
                now,
            ),
        )
        DB.commit()
    except sqlite3.IntegrityError:
        return web.Response(status=409, text="Account already exists")

    print("\n" + "=" * 60, flush=True)
    print(f"[REGISTER] Account created: {user_name} (id={acc_id})", flush=True)
    print(f"[EMAIL]    userEmail={user_email} | parentEmail={parent_email} | isOfAge={is_of_age}", flush=True)
    print(f"[CODE]     UNLOCK / VERIFY CODE: {verify_code}", flush=True)
    print("=" * 60 + "\n", flush=True)

    row = DB.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    return web.json_response(format_account(row, populate_avatar=True), status=201)


async def update_account(request: web.Request):
    acc_id = request.match_info["id"]
    row = DB.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    if not row:
        return web.Response(status=404, text="Not Found")

    body = await request.json()

    if "login_request" in body:
        new_token = uuid.uuid4().hex
        DB.execute("UPDATE accounts SET login_token = ? WHERE id = ?", (new_token, acc_id))
    safe_keys = {k: v for k, v in body.items() if k not in ("gandalf", "userPass")}
    print(f"[ACCOUNT PUT] {row['user_name']} ({acc_id}): {safe_keys}", flush=True)
    if "userStatus" in body:
        new_status = "active" if body["userStatus"] == "approved" else body["userStatus"]
        DB.execute("UPDATE accounts SET user_status = ? WHERE id = ?", (new_status, acc_id))
        print(f"[ACCOUNT]  {row['user_name']} userStatus -> {new_status!r} (raw={body['userStatus']!r})", flush=True)
    if "coins" in body:
        DB.execute("UPDATE accounts SET coins = ? WHERE id = ?", (int(body["coins"]), acc_id))
    if "parentEmail" in body:
        DB.execute("UPDATE accounts SET parent_email = ? WHERE id = ?", (body["parentEmail"], acc_id))
        print(f"[EMAIL]    {row['user_name']} parentEmail -> {body['parentEmail']!r} | VERIFY CODE: {row['verify_code']}", flush=True)
    if "userName" in body:
        DB.execute("UPDATE accounts SET user_name = ? WHERE id = ?", (body["userName"], acc_id))
    if "userEmail" in body:
        DB.execute("UPDATE accounts SET user_email = ? WHERE id = ?", (body["userEmail"], acc_id))
    if "gandalf" in body:
        DB.execute("UPDATE accounts SET password_hash = ? WHERE id = ?", (hash_pw(body["gandalf"]), acc_id))
    if "userAvatar" in body:
        DB.execute("UPDATE accounts SET user_avatar = ? WHERE id = ?", (body["userAvatar"], acc_id))
    if "gemBool" in body:
        DB.execute("UPDATE accounts SET gem_bool = ? WHERE id = ?", (body["gemBool"], acc_id))
    if "spendBoolv2" in body:
        DB.execute("UPDATE accounts SET spend_bool_v2 = ? WHERE id = ?", (body["spendBoolv2"], acc_id))
    if "featuredBool" in body:
        DB.execute("UPDATE accounts SET featured_bool = ? WHERE id = ?", (body["featuredBool"], acc_id))
    if "ownsBoard" in body:
        DB.execute("UPDATE accounts SET owns_board = ? WHERE id = ?", (1 if body["ownsBoard"] else 0, acc_id))
    if "completed" in body:
        DB.execute("UPDATE accounts SET completed = ? WHERE id = ?", (1 if body["completed"] else 0, acc_id))
    if "eduAccount" in body:
        DB.execute("UPDATE accounts SET edu_account = ? WHERE id = ?", (int(body["eduAccount"]), acc_id))

    if "followUser" in body:
        target_id = body["followUser"]
        following = json.loads(row["following"])
        if target_id not in following:
            following.append(target_id)
            DB.execute("UPDATE accounts SET following = ? WHERE id = ?", (json.dumps(following), acc_id))
        target_row = DB.execute("SELECT followers FROM accounts WHERE id = ?", (target_id,)).fetchone()
        if target_row:
            followers = json.loads(target_row["followers"])
            if acc_id not in followers:
                followers.append(acc_id)
                DB.execute("UPDATE accounts SET followers = ? WHERE id = ?", (json.dumps(followers), target_id))

    if "unFollowUser" in body:
        target_id = body["unFollowUser"]
        following = json.loads(row["following"])
        if target_id in following:
            following.remove(target_id)
            DB.execute("UPDATE accounts SET following = ? WHERE id = ?", (json.dumps(following), acc_id))
        target_row = DB.execute("SELECT followers FROM accounts WHERE id = ?", (target_id,)).fetchone()
        if target_row:
            followers = json.loads(target_row["followers"])
            if acc_id in followers:
                followers.remove(acc_id)
                DB.execute("UPDATE accounts SET followers = ? WHERE id = ?", (json.dumps(followers), target_id))

    DB.commit()
    updated = DB.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone()
    return web.json_response(format_account(updated, populate_avatar=True))


async def get_squares(request: web.Request):
    limit = int(request.query.get("limit", 24))
    cond_raw = request.query.get("conditions", "{}")
    try:
        cond = json.loads(urllib.parse.unquote(cond_raw))
    except Exception:
        cond = {}

    sql = "SELECT * FROM squares WHERE 1=1"
    params: list = []
    if "squareClass" in cond:
        sql += " AND square_class = ?"
        params.append(cond["squareClass"])
    if "status" in cond:
        sql += " AND status = ?"
        params.append(cond["status"])
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)

    rows = DB.execute(sql, params).fetchall()
    items = []
    for r in rows:
        item = format_square(r)
        item["texture"] = resolve_media_url(request, item["texture"])
        items.append(item)
    return web.json_response(items)


async def get_square_by_id(request: web.Request):
    sq_id = urllib.parse.unquote(request.match_info["id"])
    row = DB.execute("SELECT * FROM squares WHERE id = ?", (sq_id,)).fetchone()
    if not row:
        return web.Response(status=404, text="Not Found")
    item = format_square(row)
    item["texture"] = resolve_media_url(request, item["texture"])
    return web.json_response(item)


async def get_features(request: web.Request):
    rows = DB.execute("SELECT id FROM squares WHERE square_class = 'Game' ORDER BY created_at DESC LIMIT 6").fetchall()
    return web.json_response([{"squareID": r["id"]} for r in rows])


async def get_featured_squares(request: web.Request):
    rows = DB.execute("SELECT * FROM squares ORDER BY created_at DESC LIMIT 6").fetchall()
    items = []
    for r in rows:
        item = format_square(r)
        item["texture"] = resolve_media_url(request, item["texture"])
        items.append(item)
    return web.json_response(items)


async def get_game_squares(request: web.Request):
    rows = DB.execute("SELECT * FROM squares WHERE square_class = 'Game' ORDER BY views DESC, created_at DESC LIMIT 12").fetchall()
    items = []
    for r in rows:
        item = format_square(r)
        item["texture"] = resolve_media_url(request, item["texture"])
        items.append(item)
    return web.json_response(items)


async def get_project_by_id(request: web.Request):
    proj_id = request.match_info["id"]
    row = DB.execute("SELECT * FROM projects WHERE id = ?", (proj_id,)).fetchone()
    if not row:
        return web.Response(status=404, text="Not Found")

    if request.query.get("select") == "play_counter":
        return web.json_response({"_id": row["id"], "play_counter": row["play_counter"]})

    print(f"[PROJECT GET] type={row['project_type']} id={proj_id} title={row['title']!r} bytes={len(row['hydrated_json'])}", flush=True)
    return web.Response(text=row["hydrated_json"], content_type="application/json")


async def save_board(request: web.Request):
    body = await request.json()
    board_id = body.get("_id") or body.get("id") or uuid.uuid4().hex[:24]
    body["_id"] = board_id
    raw_str = json.dumps(body)
    DB.execute(
        """
        INSERT INTO projects (id, project_type, title, owner, raw_json, hydrated_json)
        VALUES (?, 'Board', ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET raw_json=excluded.raw_json, hydrated_json=excluded.hydrated_json, title=excluded.title
        """,
        (board_id, body.get("title", ""), body.get("owner", ""), raw_str, raw_str),
    )
    DB.commit()
    return web.json_response(body, status=201)


async def upload_zip(request: web.Request):
    proj_type = request.query.get("type", "Board")
    project_json_str = None
    zip_bytes = None

    if (request.content_type or "").startswith("multipart/"):
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "projectJSON":
                project_json_str = await part.text()
            elif part.name == "file":
                zip_bytes = await part.read(decode=False)
    else:
        post = await request.post()
        project_json_str = post.get("projectJSON")
        file_field = post.get("file")
        if hasattr(file_field, "file"):
            zip_bytes = file_field.file.read()

    if not project_json_str:
        return web.Response(status=400, text="Missing projectJSON")

    top_json = json.loads(project_json_str)
    sub_assets: dict[str, dict] = {}
    board_lookup: list[dict] = []
    anim_lookup: list[dict] = []
    brain_lookup: list[dict] = []
    seen_lookup_ids: set[str] = set()

    if zip_bytes:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            for name in zf.namelist():
                try:
                    content = zf.read(name).decode("utf-8")
                    asset_json = json.loads(content)
                    prefix = name.split("|", 1)[0].lower() if "|" in name else ""
                    guid = name.split("|", 1)[1] if "|" in name else asset_json.get("id", name)
                    asset_json["_id"] = asset_json.get("_id") or guid
                    sub_assets[guid] = asset_json
                    if "id" in asset_json:
                        sub_assets[asset_json["id"]] = asset_json

                    uid = asset_json["_id"]
                    if uid not in seen_lookup_ids:
                        seen_lookup_ids.add(uid)
                        if "wireframe" in asset_json:
                            pass  # BloxelLevel, inlined inside structure.levels
                        elif "characterJumpHeight" in asset_json or "boundingRect" in asset_json or "characterRunSpeed" in asset_json:
                            pass  # BloxelCharacter, inlined inside structure.character
                        elif "size" in asset_json and "boards" in asset_json:
                            pass  # BloxelMegaBoard, inlined inside structure.background
                        elif "anim" in prefix or "frameRate" in asset_json or "frames" in asset_json:
                            anim_lookup.append(asset_json)
                        elif "brain" in prefix or ("colors" in asset_json and "palette" not in asset_json):
                            brain_lookup.append(asset_json)
                        elif "board" in prefix or ("colors" in asset_json and "palette" in asset_json):
                            board_lookup.append(asset_json)
                except Exception as ex:
                    print(f"[UPLOADZIP WARN] Failed to parse zip entry {name!r}: {ex}", flush=True)

    server_id = top_json.get("_id") or top_json.get("id") or uuid.uuid4().hex[:24]
    top_json["_id"] = server_id
    top_json["ugcApproved"] = True

    if proj_type == "Game":
        hydrated = hydrate_game_slim(top_json, sub_assets, board_lookup, anim_lookup, brain_lookup, server_id)
    else:
        hydrated = hydrate_project_json(top_json, sub_assets, proj_type, server_id)
        hydrated["ugcApproved"] = True

    print(
        f"[UPLOADZIP] type={proj_type} id={server_id} title={top_json.get('title')!r} "
        f"boards={len(board_lookup)} anims={len(anim_lookup)} brains={len(brain_lookup)}",
        flush=True,
    )

    DB.execute(
        """
        INSERT INTO projects (id, project_type, title, owner, raw_json, hydrated_json)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            raw_json=excluded.raw_json,
            hydrated_json=excluded.hydrated_json,
            title=excluded.title
        """,
        (
            server_id,
            proj_type,
            top_json.get("title", "Untitled"),
            top_json.get("owner", ""),
            json.dumps(top_json),
            json.dumps(hydrated),
        ),
    )
    DB.commit()
    return web.json_response({"_id": server_id})


async def upload_image(request: web.Request, target_dir: Path, url_prefix: str):
    reader = await request.multipart()
    saved_name = None
    while True:
        part = await reader.next()
        if part is None:
            break
        if part.filename:
            safe_name = os.path.basename(part.filename)
            data = await part.read(decode=False)
            (target_dir / safe_name).write_bytes(data)
            saved_name = safe_name

    if not saved_name:
        return web.Response(status=400, text="No file uploaded")
    return web.Response(text=f"{public_base_url(request)}{url_prefix}/{saved_name}")


async def upload_cover(request: web.Request):
    return await upload_image(request, COVERS_DIR, "/uploads/covers")


async def upload_screenshot(request: web.Request):
    return await upload_image(request, SCREENSHOTS_DIR, "/uploads/screenshots")


async def handle_report(request: web.Request):
    target_id = request.match_info.get("id", "")
    body = await request.text()
    DB.execute(
        "INSERT INTO reports (target_type, target_id, payload) VALUES (?, ?, ?)",
        (request.path, target_id, body),
    )
    DB.commit()
    return web.json_response({"status": "ok"})


# ---------------------------------------------------------------------------
# S3 Utility & Glu Migration Stubs
# ---------------------------------------------------------------------------

async def s3_get_user_zip(request: web.Request):
    user_id = request.match_info["id"]
    user_dir = CLOUD_DIR / user_id
    buf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if user_dir.exists():
            for p in user_dir.rglob("*"):
                if p.is_file():
                    zf.write(p, p.relative_to(user_dir))
                    count += 1
    print(f"[CLOUD SYNC GET] user={user_id} files={count} zip_bytes={len(buf.getvalue())}", flush=True)
    return web.Response(body=buf.getvalue(), content_type="application/zip")


async def s3_upload_user_file(request: web.Request):
    user_id = request.match_info["id"]
    user_dir = CLOUD_DIR / user_id
    user_dir.mkdir(parents=True, exist_ok=True)
    reader = await request.multipart()
    while True:
        part = await reader.next()
        if part is None:
            break
        rel = (part.filename or part.name or "save.json").lstrip("/").replace("\\", "/")
        if rel.startswith(f"{user_id}/"):
            rel = rel[len(user_id) + 1:]
        dest = (user_dir / rel).resolve()
        if str(dest).startswith(str(user_dir.resolve())):
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = await part.read(decode=False)
            dest.write_bytes(data)
            print(f"[CLOUD SYNC PUT] user={user_id} file={rel} ({len(data)} bytes)", flush=True)
    return web.json_response({"status": "ok"})


async def s3_remove_user_file(request: web.Request):
    body = await request.json()
    key = body.get("key", "").lstrip("/").replace("\\", "/")
    target = (CLOUD_DIR / key).resolve()
    if str(target).startswith(str(CLOUD_DIR.resolve())) and target.is_file():
        target.unlink()
        print(f"[CLOUD SYNC DEL] {key}", flush=True)
    return web.json_response({"status": "ok"})


async def s3_capture_stub(request: web.Request):
    return web.json_response([])


async def glu_notifications(request: web.Request):
    return web.json_response([])


async def glu_user(request: web.Request):
    return web.json_response({"status": "ok"})


# ---------------------------------------------------------------------------
# App Setup
# ---------------------------------------------------------------------------

@web.middleware
async def request_logger(request: web.Request, handler):
    if request.path.startswith("/socket.io"):
        return await handler(request)
    try:
        resp = await handler(request)
        print(f"[HTTP] {request.method} {request.path_qs} -> {resp.status}", flush=True)
        return resp
    except web.HTTPException as ex:
        print(f"[HTTP] {request.method} {request.path_qs} -> {ex.status}", flush=True)
        raise


def create_app() -> web.Application:
    app = web.Application(client_max_size=64 * 1024 * 1024, middlewares=[request_logger])

    # Socket.IO
    app.router.add_get("/socket.io/", socketio_handler)
    app.router.add_get("/socket.io", socketio_handler)

    # Core v2 API
    app.router.add_get("/v2/config/{token}", get_config)
    app.router.add_get("/v2/yellowHues.json", get_yellow_hues)
    app.router.add_get("/v2/news/", get_news)
    app.router.add_get("/v2/news/{id}", get_news_by_id)
    app.router.add_get("/v2/avatars/", get_avatars)
    app.router.add_post("/v2/devices", post_devices)

    # Accounts
    app.router.add_get("/v2/accounts", get_accounts)
    app.router.add_get("/v2/accounts/", get_accounts)
    app.router.add_post("/v2/accounts", create_account)
    app.router.add_post("/v2/accounts/", create_account)
    app.router.add_get("/v2/accounts/{id}", get_account_by_id)
    app.router.add_put("/v2/accounts/{id}", update_account)

    # Squares & Featured
    app.router.add_get("/v2/squares/", get_squares)
    app.router.add_get("/v2/squares/{id}", get_square_by_id)
    app.router.add_get("/v2/features/", get_features)
    app.router.add_get("/v2/featuredSquares/", get_featured_squares)
    app.router.add_get("/v2/gameSquares/{filter}/", get_game_squares)

    # Projects (download & board save)
    app.router.add_post("/v2/boards", save_board)
    for route in ("boards", "animations", "fullcharacter", "characters", "fullmegaboard", "megaboards", "fast-game", "games", "levels", "programs"):
        app.router.add_get(f"/v2/{route}/{{id}}", get_project_by_id)

    # Uploads & Reports
    app.router.add_post("/uploadZip", upload_zip)
    app.router.add_post("/uploadCover", upload_cover)
    app.router.add_post("/uploadScreenshot", upload_screenshot)
    app.router.add_post("/report", handle_report)
    app.router.add_post("/reportUser/{id}", handle_report)
    app.router.add_post("/reportSquare/{id}", handle_report)

    # Static uploaded covers & screenshots
    app.router.add_static("/uploads/covers", str(COVERS_DIR))
    app.router.add_static("/uploads/screenshots", str(SCREENSHOTS_DIR))

    # S3 utility endpoints (mounted under /s3 and root)
    for prefix in ("", "/s3", "/s3-sync"):
        app.router.add_get(f"{prefix}/users/{{id}}", s3_get_user_zip)
        app.router.add_post(f"{prefix}/users/{{id}}", s3_upload_user_file)
        app.router.add_put(f"{prefix}/users/remove", s3_remove_user_file)
        app.router.add_get(f"{prefix}/capture", s3_capture_stub)
        app.router.add_get(f"{prefix}/captureData/{{device}}/{{suffix}}", s3_capture_stub)

    # Glu migration stubs (mounted at both root and /glu)
    for prefix in ("", "/glu"):
        app.router.add_get(f"{prefix}/builder/notification", glu_notifications)
        app.router.add_post(f"{prefix}/builder/user", glu_user)

    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description="Bloxels Builder Legacy Replacement Server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=5000, help="Port to listen on (default: 5000)")
    args = parser.parse_args()

    av_cnt = DB.execute("SELECT COUNT(*) FROM avatars").fetchone()[0]
    sq_cnt = DB.execute("SELECT COUNT(*) FROM squares").fetchone()[0]
    nw_cnt = DB.execute("SELECT COUNT(*) FROM news").fetchone()[0]
    print("=" * 60, flush=True)
    print(f"Bloxels Revival Server v2 on http://{args.host}:{args.port}", flush=True)
    print(f"DB: {DB_PATH} | Avatars: {av_cnt} | Squares: {sq_cnt} | News: {nw_cnt}", flush=True)
    pending = DB.execute("SELECT user_name, verify_code, user_status FROM accounts WHERE verify_code != ''").fetchall()
    for acc in pending:
        print(f"  Account: {acc['user_name']} | status={acc['user_status']} | CODE={acc['verify_code']}", flush=True)
    print("=" * 60, flush=True)
    web.run_app(create_app(), host=args.host, port=args.port, access_log=logging.getLogger("aiohttp.access"))
