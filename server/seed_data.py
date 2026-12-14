"""
Seed data for Bloxels Builder replacement server.
Creates 5 starter 13x13 pixel-art avatar boards (with full BloxelBoard palette),
starter featured squares for the home menu widget, and a welcome news item.
"""
import datetime
import json
import struct
import uuid
import zlib


DEFAULT_PALETTE = [
    {"r": 0.90, "g": 0.22, "b": 0.21, "a": 1.0},  # 0: Red
    {"r": 0.16, "g": 0.50, "b": 0.93, "a": 1.0},  # 1: Blue
    {"r": 0.26, "g": 0.76, "b": 0.34, "a": 1.0},  # 2: Green
    {"r": 0.98, "g": 0.84, "b": 0.18, "a": 1.0},  # 3: Yellow
    {"r": 0.96, "g": 0.51, "b": 0.12, "a": 1.0},  # 4: Orange
    {"r": 0.94, "g": 0.38, "b": 0.68, "a": 1.0},  # 5: Pink
    {"r": 0.58, "g": 0.30, "b": 0.84, "a": 1.0},  # 6: Purple
    {"r": 0.96, "g": 0.96, "b": 0.96, "a": 1.0},  # 7: White
]


def _grid_from_art(rows: list[str], legend: dict[str, int]) -> list[list[int]]:
    grid = [[0 for _ in range(13)] for _ in range(13)]
    for y, line in enumerate(rows[:13]):
        for x, ch in enumerate(line[:13]):
            grid[y][x] = legend.get(ch, 0)
    return grid


# BlockColor enum: 0=Blank, 1=Red, 2=Orange, 3=Yellow, 4=Green, 5=Blue, 6=Purple, 7=Pink, 8=White
AVATAR_TEMPLATES = [
    (
        "Smiley Avatar",
        [
            ".............",
            "...YYYYYYY...",
            "..YYYYYYYYY..",
            ".YYYYYYYYYYY.",
            ".YYYBYYYBYYY.",
            ".YYYBYYYBYYY.",
            ".YYYYYYYYYYY.",
            ".YYYYYYYYYYY.",
            ".YYRYYYYYRYY.",
            "..YYRRRRRYY..",
            "..YYYYYYYYY..",
            "...YYYYYYY...",
            ".............",
        ],
        {".": 0, "R": 1, "O": 2, "Y": 3, "G": 4, "B": 5, "P": 6, "K": 7, "W": 8},
    ),
    (
        "Robot Avatar",
        [
            "......R......",
            "......W......",
            "..BBBBBBBBB..",
            ".BWWWWWWWWWB.",
            ".BWGGGGGGGWB.",
            ".BWGWGWGWGWB.",
            ".BWGGGGGGGWB.",
            ".BWWWWWWWWWB.",
            ".BWWRRRRRWWB.",
            "..BBBBBBBBB..",
            "....B...B....",
            "...BB...BB...",
            ".............",
        ],
        {".": 0, "R": 1, "O": 2, "Y": 3, "G": 4, "B": 5, "P": 6, "K": 7, "W": 8},
    ),
    (
        "Alien Avatar",
        [
            "...G.....G...",
            "....G...G....",
            "...GGGGGGG...",
            "..GGGGGGGGG..",
            ".GGPPGGGPPGG.",
            ".GGPPGGGPPGG.",
            ".GGGGGGGGGGG.",
            "..GGGGGGGGG..",
            "..GGWWWWWGG..",
            "...GGGGGGG...",
            "....G...G....",
            "...GG...GG...",
            ".............",
        ],
        {".": 0, "R": 1, "O": 2, "Y": 3, "G": 4, "B": 5, "P": 6, "K": 7, "W": 8},
    ),
    (
        "Heart Avatar",
        [
            ".............",
            "..RRR...RRR..",
            ".RRRRR.RRRRR.",
            "RRRKRRRRRRRRR",
            "RRKWRRRRRRRRR",
            "RRRRRRRRRRRRR",
            ".RRRRRRRRRRR.",
            "..RRRRRRRRR..",
            "...RRRRRRR...",
            "....RRRRR....",
            ".....RRR.....",
            "......R......",
            ".............",
        ],
        {".": 0, "R": 1, "O": 2, "Y": 3, "G": 4, "B": 5, "P": 6, "K": 7, "W": 8},
    ),
    (
        "Hero Avatar",
        [
            ".....PPP.....",
            "...PPPPPPP...",
            "..PPPPPPPPP..",
            "..PPYYYYYPP..",
            "..PYBYBYBYP..",
            "..PYYYYYYYP..",
            "...YYYYYYY...",
            "..BBBBBBBBB..",
            ".BBYYYYYYYBB.",
            "..BBBBBBBBB..",
            "...BB...BB...",
            "..BBB...BBB..",
            ".............",
        ],
        {".": 0, "R": 1, "O": 2, "Y": 3, "G": 4, "B": 5, "P": 6, "K": 7, "W": 8},
    ),
]


def make_png_from_grid(grid: list[list[int]], scale: int = 16) -> bytes:
    """Render a 13x13 BlockColor grid to an RGBA PNG in pure Python."""
    palette_rgb = {
        0: (32, 36, 52, 255),
        1: (230, 56, 54, 255),
        2: (245, 130, 31, 255),
        3: (250, 214, 46, 255),
        4: (66, 194, 87, 255),
        5: (41, 128, 237, 255),
        6: (148, 77, 214, 255),
        7: (240, 97, 173, 255),
        8: (245, 245, 245, 255),
    }
    size = 13 * scale
    raw_rows = bytearray()
    for y in range(size):
        raw_rows.append(0)  # filter type 0
        gy = y // scale
        for x in range(size):
            gx = x // scale
            r, g, b, a = palette_rgb.get(grid[gy][gx], (32, 36, 52, 255))
            raw_rows.extend((r, g, b, a))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), 6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def make_blank_board_json(board_id: str, title: str, owner: str = "system", color_grid=None) -> dict:
    """Create a valid 13x13 BloxelBoard JSON object matching BloxelBoard.FromReader."""
    if color_grid is None:
        rows, legend = AVATAR_TEMPLATES[0][1], AVATAR_TEMPLATES[0][2]
        color_grid = _grid_from_art(rows, legend)

    flat_colors = [color_grid[12 - j][i] for i in range(13) for j in range(13)]
    return {
        "_id": board_id,
        "id": board_id,
        "title": title,
        "owner": owner,
        "palette": DEFAULT_PALETTE,
        "colors": flat_colors,
        "tags": ["starter"],
        "isDirty": False,
        "builtWithVersion": 1,
        "seeded_v": 3,
    }


def seed_database(db, covers_dir=None):
    cur = db.cursor()

    # Repair any existing avatar boards missing "colors" or "palette"
    existing_avatars = cur.execute(
        "SELECT a.project_id, p.raw_json FROM avatars a JOIN projects p ON a.project_id = p.id"
    ).fetchall()
    for idx, row in enumerate(existing_avatars):
        try:
            data = json.loads(row["raw_json"])
        except Exception:
            data = {}
        if "colors" not in data or "palette" not in data or data.get("seeded_v", 0) < 3:
            tpl = AVATAR_TEMPLATES[idx % len(AVATAR_TEMPLATES)]
            fixed = make_blank_board_json(
                row["project_id"], tpl[0], color_grid=_grid_from_art(tpl[1], tpl[2])
            )
            fixed_str = json.dumps(fixed)
            cur.execute(
                "UPDATE projects SET title = ?, raw_json = ?, hydrated_json = ? WHERE id = ?",
                (tpl[0], fixed_str, fixed_str, row["project_id"]),
            )

    # Ensure 5 starter avatars exist for the 5 registration avatar slots
    avatar_count = cur.execute("SELECT COUNT(*) FROM avatars").fetchone()[0]
    while avatar_count < len(AVATAR_TEMPLATES):
        tpl = AVATAR_TEMPLATES[avatar_count]
        avatar_id = str(uuid.uuid4())
        avatar_json = make_blank_board_json(
            avatar_id, tpl[0], color_grid=_grid_from_art(tpl[1], tpl[2])
        )
        avatar_str = json.dumps(avatar_json)
        cur.execute(
            "INSERT INTO projects (id, project_type, title, owner, raw_json, hydrated_json) VALUES (?, ?, ?, ?, ?, ?)",
            (avatar_id, "Board", tpl[0], "system", avatar_str, avatar_str),
        )
        cur.execute("INSERT OR IGNORE INTO avatars (project_id) VALUES (?)", (avatar_id,))
        avatar_count += 1

    # Ensure cover PNGs exist for news and starter featured squares
    news_img_rel = "/uploads/covers/welcome_news.png"
    starter_game_img_rel = "/uploads/covers/starter_game.png"
    if covers_dir is not None:
        welcome_png = covers_dir / "welcome_news.png"
        if not welcome_png.is_file():
            welcome_png.write_bytes(make_png_from_grid(_grid_from_art(AVATAR_TEMPLATES[0][1], AVATAR_TEMPLATES[0][2])))
        game_png = covers_dir / "starter_game.png"
        if not game_png.is_file():
            game_png.write_bytes(make_png_from_grid(_grid_from_art(AVATAR_TEMPLATES[4][1], AVATAR_TEMPLATES[4][2])))

    cur.execute("SELECT COUNT(*) FROM news")
    if cur.fetchone()[0] == 0:
        news_id = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO news (id, title, body, image_url, interactive, type) VALUES (?, ?, ?, ?, ?, ?)",
            (
                news_id,
                "Welcome Back to Bloxels!",
                "Community revival server is online. Create, upload to the Infinity Wall, and share your games!",
                news_img_rel,
                "",
                0,
            ),
        )
    else:
        cur.execute("UPDATE news SET image_url = ? WHERE image_url = '' OR image_url IS NULL", (news_img_rel,))

    # Seed starter square if squares table is empty so the left-menu featured widget loads cleanly
    cur.execute("SELECT COUNT(*) FROM squares")
    if cur.fetchone()[0] == 0:
        proj_id = str(uuid.uuid4())
        board_json = make_blank_board_json(
            proj_id, "Starter Island", owner="BloxelsRevival",
            color_grid=_grid_from_art(AVATAR_TEMPLATES[4][1], AVATAR_TEMPLATES[4][2])
        )
        board_str = json.dumps(board_json)
        cur.execute(
            "INSERT INTO projects (id, project_type, title, owner, raw_json, hydrated_json) VALUES (?, ?, ?, ?, ?, ?)",
            (proj_id, "Board", "Starter Island", "BloxelsRevival", board_str, board_str),
        )
        now = datetime.datetime.utcnow().isoformat() + "Z"
        cur.execute(
            """
            INSERT INTO squares (id, x, y, owner, publisher, project_id, square_class, texture, title, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("0|0", 0, 0, "BloxelsRevival", "system", proj_id, "Board", starter_game_img_rel, "Starter Island", now),
        )

    
    # Ensure system account "BloxelsRevival" exists for starter square owner lookups
    if not cur.execute("SELECT 1 FROM accounts WHERE id = 'BloxelsRevival'").fetchone():
        av_row = cur.execute("SELECT project_id FROM avatars LIMIT 1").fetchone()
        av_id = av_row["project_id"] if av_row else ""
        now = datetime.datetime.utcnow().isoformat() + "Z"
        cur.execute(
            """
            INSERT INTO accounts (
                id, user_name, user_email, password_hash, login_token, user_avatar,
                user_status, completed, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', 1, ?)
            """,
            ("BloxelsRevival", "BloxelsRevival", "revival@local.bloxels", "", "", av_id, now),
        )

    # Ensure at least 2 news items exist (UIPopupNews loops i < 2 on low-RAM devices)
    if cur.execute("SELECT COUNT(*) FROM news").fetchone()[0] < 2:
        cur.execute(
            "INSERT INTO news (id, title, body, image_url, interactive, type) VALUES (?, ?, ?, ?, ?, ?)",
            (
                str(uuid.uuid4()),
                "Infinity Wall Open",
                "Build boards, characters, and games, then claim a square on the Infinity Wall!",
                starter_game_img_rel,
                "0|0",
                2,
            ),
        )

    db.commit()
