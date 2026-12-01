"""Расследование инфляции в «Ферме деда» — ТОЛЬКО ЧТЕНИЕ, ничего не меняет (запуск на сервере от пользователя ferma):
    sudo -u ferma /opt/ferma/repo/NOXARGENT_STUDIO/apps/ferma-game/bot/.venv/bin/python \
        /opt/ferma/repo/NOXARGENT_STUDIO/apps/ferma-game/deploy/inflation_report.py

Что печатает:
 1) рост капитала 5 самых богатых по копиям базы (ferma-*.sqlite3.gz) и момент взрывного роста;
 2) признаки причин: сколько игровых месяцев прожито против реального времени (ускорение месяца по кругу),
    «Поторопили время» в истории, компенсации (выданы один раз или повторно), бусты, долг;
 3) у скольких игроков сработало и сколько «лишних» денег (капитал сверх честного потолка по возрасту фермы);
 4) топ-10 после «деноминации» (всем делим на одно число) и после «отката к копии до бага».
Капитал считается той же формулой, что в игре (farm_capital.py = engine.js).
"""
import gzip
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "bot"))
import farm_capital as fc  # noqa: E402
from config import load  # noqa: E402

BACKUPS = Path(os.environ.get("FERMA_BACKUPS", "/opt/ferma/backups"))
MONTH_MIN = 15
DAY = 86400


def honest_ceiling(age_days: float) -> float:
    """Честный потолок капитала по возрасту фермы — с запасом ×10 к самому активному игроку из sim
    (1 млн за ~2 ч, 1 млрд за ~2,5 дня, дальше ×10 за 2 дня)."""
    pts = [(0.0, 1.6e4), (0.08, 1e6), (0.4, 1e7), (1.2, 1e8), (2.5, 1e9)]
    if age_days >= pts[-1][0]:
        lg = 9 + (age_days - 2.5) / 2.0
    else:
        for (a0, c0), (a1, c1) in zip(pts, pts[1:]):
            if age_days <= a1:
                lg = math.log10(c0) + (math.log10(c1) - math.log10(c0)) * (age_days - a0) / (a1 - a0)
                break
    return 10 ** (lg + 1)  # ×10 запас


def stamp_of(name: str) -> float:
    m = re.search(r"(\d{8})-(\d{4})", name)
    return time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")) if m else 0


def read_db(path: Path) -> dict:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    out = {}
    for uid, data in con.execute("SELECT user_id, data FROM saves"):
        try:
            g = (json.loads(data) or {}).get("game") or {}
        except ValueError:
            continue
        if "money" in g and g.get("phase") != "clean":
            out[uid] = g
    names = {}
    for q in ("SELECT CAST(substr(player_key,4) AS INTEGER), name FROM players WHERE player_key LIKE 'tg:%'", "SELECT user_id, first_name FROM users"):
        try:
            for uid, nm in con.execute(q):
                if nm and uid not in names:
                    names[uid] = nm
        except sqlite3.OperationalError:
            pass
    grants = []
    try:
        con.row_factory = sqlite3.Row
        grants = [dict(r) for r in con.execute("SELECT * FROM grants")]
    except sqlite3.OperationalError:
        pass
    con.close()
    return {"saves": out, "names": names, "grants": grants}


def info(g: dict, at: float) -> dict:
    started = (g.get("startedAt") or at * 1000) / 1000
    age = max(1e-3, (at - started) / DAY)
    hist = g.get("history") or []
    skips = sum(1 for h in hist if "Поторопили время" in str(h.get("t", "")))
    return {"cap": fc.capital(g), "month": g.get("month") or 0, "age": age, "real_months": age * 24 * 60 / MONTH_MIN,
            "skips_hist": skips, "hist_len": len(hist), "grants": len(g.get("grants") or []),
            "boost": max([(g.get("boost") or {}).get(k) or 0 for k in ("double", "grow")] + [0]) / 1000,
            "money": g.get("money") or 0, "debt": g.get("debt") or 0, "lvl": fc.level(g)}


def f(n: float) -> str:
    a = abs(n)
    for d, s in ((1e18, "млн трлн"), (1e15, "тыс трлн"), (1e12, "трлн"), (1e9, "млрд"), (1e6, "млн")):
        if a >= d:
            return f"{n / d:.2f} {s}"
    return f"{round(n):,}".replace(",", " ")


def main() -> None:
    cfg = load()
    now = time.time()
    cur = read_db(cfg.db_path)
    files = sorted(BACKUPS.glob("ferma-2*.sqlite3.gz"), key=lambda p: stamp_of(p.name))
    snaps = []
    with tempfile.TemporaryDirectory() as tmp:
        for p in files:
            db = Path(tmp) / "b.sqlite3"
            with gzip.open(p, "rb") as src, open(db, "wb") as dst:
                shutil.copyfileobj(src, dst)
            d = read_db(db)
            t = stamp_of(p.name)
            snaps.append((p.name[6:19], t, {uid: info(g, t) for uid, g in d["saves"].items()}, d["saves"]))
            db.unlink()
    nowinfo = {uid: info(g, now) for uid, g in cur["saves"].items()}
    snaps.append(("СЕЙЧАС", now, nowinfo, cur["saves"]))
    name = lambda uid: (cur["names"].get(uid) or f"id {uid}")[:22]  # noqa: E731

    # 1) рост топ-5
    top5 = sorted(nowinfo, key=lambda u: -nowinfo[u]["cap"])[:5]
    print("=== 1. Рост капитала 5 самых богатых по копиям базы ===")
    for uid in top5:
        print(f"\n{name(uid)} (id {uid}), ферме {nowinfo[uid]['age']:.1f} дн, уровень {nowinfo[uid]['lvl']}")
        prev = None
        for lab, t, inf, _ in snaps:
            if uid not in inf:
                continue
            i = inf[uid]
            jump = ""
            if prev and prev[1] > 0 and t > prev[0]:
                per_day = (max(i["cap"], 1) / max(prev[1], 1)) ** (DAY / (t - prev[0]))
                if per_day > 10:
                    jump = f"  ← ВЗРЫВ: ×{per_day:.3g} в сутки"
            over = i["month"] / max(1, i["real_months"])
            print(f"  {lab:>14}: капитал {f(i['cap']):>18} · игровых месяцев {i['month']:>6} (реального времени хватило бы на {i['real_months']:.0f}, ×{over:.1f})"
                  f" · «Поторопили» в истории {i['skips_hist']}/{i['hist_len']}{jump}")
            prev = (t, i["cap"])

    # 2) признаки причин
    print("\n=== 2. Признаки причин (у всех игроков сейчас) ===")
    fast = [u for u, i in nowinfo.items() if i["month"] > 1.5 * i["real_months"] + 20]
    print(f"Месяцев больше, чем позволяет реальное время (ускорение месяца по кругу): {len(fast)} игрок(ов) из {len(nowinfo)}")
    for u in sorted(fast, key=lambda u: -nowinfo[u]["month"] / max(1, nowinfo[u]["real_months"]))[:15]:
        i = nowinfo[u]
        print(f"   {name(u):<22} месяцев {i['month']:>6} при возможных {i['real_months']:.0f} (×{i['month'] / max(1, i['real_months']):.0f}), капитал {f(i['cap'])}")
    g = cur["grants"]
    print(f"Компенсации: всего {len(g)}, подтверждено игрой {sum(1 for x in g if x.get('confirmed_at'))}, ждут {sum(1 for x in g if not x.get('confirmed_at'))};"
          f" деньгами {f(sum(x.get('money') or 0 for x in g))}")
    dup = [(u, i['grants']) for u, i in nowinfo.items() if i["grants"] and len(set(cur['saves'][u].get('grants') or [])) != i["grants"]]
    print(f"   одна и та же компенсация применена в ферме повторно: {len(dup)} игрок(ов)" + (f" — {dup[:5]}" if dup else ""))
    longb = [(u, (i['boost'] - now) / 60) for u, i in nowinfo.items() if i["boost"] - now > 120 * 60]
    print(f"Бусты дольше 2 часов вперёд: {len(longb)}" + (f" — {[(name(u), round(m)) for u, m in longb[:5]]} мин" if longb else ""))
    print(f"Капитал меньше нуля (долг больше фермы): {sum(1 for i in nowinfo.values() if i['cap'] < 0)}")

    # 3) масштаб
    print("\n=== 3. У скольких сработало и сколько «лишних» денег ===")
    over = {u: i["cap"] - honest_ceiling(i["age"]) for u, i in nowinfo.items() if i["cap"] > honest_ceiling(i["age"])}
    print(f"Капитал выше честного потолка по возрасту фермы (с запасом ×10 к самому активному игроку): {len(over)} игрок(ов)")
    print(f"«Лишнее» сверх потолка в сумме: {f(sum(over.values()))}; у честных игроков капитал всего {f(sum(i['cap'] for u, i in nowinfo.items() if u not in over))}")
    # когда началось: первая копия, где у кого-то капитал выше потолка
    first = next(((lab, [u for u, i in inf.items() if i["cap"] > honest_ceiling(i["age"])]) for lab, t, inf, _ in snaps
                  if any(i["cap"] > honest_ceiling(i["age"]) for i in inf.values())), None)
    if first:
        print(f"Первая копия базы, где это уже есть: {first[0]} ({len(first[1])} игрок(ов))")

    # 4) варианты
    print("\n=== 4. Топ-10 после каждого варианта (ничего не применено) ===")
    top10 = sorted(nowinfo, key=lambda u: -nowinfo[u]["cap"])[:10]
    k = max(1.0, max(nowinfo[top10[0]]["cap"] / honest_ceiling(nowinfo[top10[0]]["age"]), 1.0)) if top10 else 1
    k = 10 ** math.ceil(math.log10(k))
    print(f"А) Деноминация: всем делим деньги и стоимость построек на {f(k)} (места сохраняются; у честных игроков капитал тоже уменьшится в {f(k)} раз)")
    print(f"Б) Откат: каждому из «превысивших» — последняя копия базы, где капитал ещё в пределах честного потолка; остальных не трогаем")
    print(f"{'#':>2} {'Игрок':<22} {'сейчас':>18} {'А) деноминация':>18} {'Б) откат':>18}  копия для отката")
    for n, u in enumerate(top10, 1):
        i = nowinfo[u]
        back, lab_b = i["cap"], "—"
        if u in over:
            back, lab_b = None, "нет копий"
            for lab, t, inf, _ in reversed(snaps[:-1]):
                if u in inf and inf[u]["cap"] <= honest_ceiling(inf[u]["age"]):
                    back, lab_b = inf[u]["cap"], lab
                    break
            if back is None:  # во всех копиях уже выше потолка — самая ранняя копия
                early = next(((lab, inf[u]["cap"]) for lab, t, inf, _ in snaps[:-1] if u in inf), None)
                if early:
                    back, lab_b = early[1], early[0] + " (самая ранняя, уже выше потолка)"
        print(f"{n:>2} {name(u):<22} {f(i['cap']):>18} {f(i['cap'] / k):>18} {f(back) if back is not None else '—':>18}  {lab_b}")


if __name__ == "__main__":
    main()
