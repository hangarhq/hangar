#!/usr/bin/env python3
"""Test de densité Hangar : paliers de VM avec une session d'agent réaliste, puis attente."""
import json, os, statistics as st, sys, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

URL = "http://127.0.0.1:8080"
KEY = open(os.path.expanduser("~/bench.key")).read().strip()
TIERS = [int(x) for x in (sys.argv[1] if len(sys.argv) > 1 else "50,100,150,200,250").split(",")]
SESSION = ("cd /root && git clone -q --depth 1 https://github.com/pallets/click && cd click && python3 -m venv .v "
           "&& .v/bin/pip -q install -e . pytest 2>&1 | tail -2 && .v/bin/pytest -q 2>&1 | tail -1")
LIGHT = "ls /root/click >/dev/null; python3 -c 'print(sum(range(200000)))'"
WINDOW_S, TICK_S = 90, 30

def api(method, path, body=None, timeout=900):
    req = urllib.request.Request(URL + path, method=method, headers={"Authorization": "Bearer " + KEY},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode(errors="replace")[:300]}
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)

def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None

def summ(xs):
    return {"n": len(xs), "p50": round(pct(xs, .5), 1), "p95": round(pct(xs, .95), 1), "max": round(max(xs), 1)} if xs else {"n": 0}

def create():
    t = time.time()
    code, r = api("POST", "/vms", {"mem_mib": 1024, "internet": True})
    return code, r, (time.time() - t) * 1000

def session(vm):
    t = time.time()
    code, r = api("POST", f"/vms/{vm}/exec", {"cmd": SESSION, "timeout": 900})
    ok = code == 200 and r.get("exit_code") == 0 and "passed" in r.get("stdout", "")
    return ok, time.time() - t, (r.get("stdout", "") + r.get("stderr", "") + r.get("error", ""))[-160:]

def light(vm):
    t = time.time()
    code, r = api("POST", f"/vms/{vm}/exec", {"cmd": LIGHT, "timeout": 60})
    return code == 200 and r.get("exit_code") == 0, (time.time() - t) * 1000

def stats():
    return api("GET", "/admin/stats")[1]

results, vms, base = [], [], stats()
base_used = base["host"]["mem_total_mib"] - base["host"]["mem_available_mib"]
log(f"base : {base_used} Mio utilisés sur l'hôte, limites {base['limits']}")
try:
    for tier in TIERS:
        need = tier - len(vms)
        log(f"=== palier {tier} : création de {need} VM")
        t0 = time.time()
        with ThreadPoolExecutor(4) as ex:
            made = list(ex.map(lambda _: create(), range(need)))
        new = [r["id"] for c, r, _ in made if c in (200, 201) and "id" in r]
        fails = [r for c, r, _ in made if not (c in (200, 201) and "id" in r)]
        vms += new
        log(f"créées {len(new)}/{need} en {time.time()-t0:.0f} s ; échecs {len(fails)} {fails[:2]}")
        t0 = time.time()
        with ThreadPoolExecutor(25) as ex:
            sess = list(ex.map(session, new))
        bad = [s for s in sess if not s[0]]
        log(f"sessions : {len(sess)-len(bad)}/{len(sess)} réussies en {time.time()-t0:.0f} s ; durée {summ([s[1] for s in sess])} ; ex. échec {bad[:1]}")
        time.sleep(20)       # la charge retombe
        # fenêtre d'attente : chaque VM reçoit une petite commande toutes les TICK_S secondes
        s0, lat, okc = stats(), [], [0, 0]
        stop = time.time() + WINDOW_S
        def ticker(chunk):
            while time.time() < stop:
                t = time.time()
                for vm in chunk:
                    ok, ms = light(vm); lat.append(ms); okc[0 if ok else 1] += 1
                time.sleep(max(0, TICK_S - (time.time() - t)))
        th = [threading.Thread(target=ticker, args=(vms[i::10],)) for i in range(10)]
        [t.start() for t in th]; [t.join() for t in th]
        s1 = stats()
        dt = s1["time"] - s0["time"]
        h0, h1 = s0["host"], s1["host"]
        cpu_host = 100 * (1 - (h1["cpu_idle_ticks"] - h0["cpu_idle_ticks"]) / (h1["cpu_total_ticks"] - h0["cpu_total_ticks"]))
        c0 = {v["id"]: v["cpu_usec"] for v in s0["vms"]}
        cpu_vm = [100 * (v["cpu_usec"] - c0[v["id"]]) / (dt * 1e6) for v in s1["vms"] if v["id"] in c0 and v["cpu_usec"] is not None and c0[v["id"]] is not None]
        rss = [v["rss_mib"] for v in s1["vms"] if v["rss_mib"]]
        used = h1["mem_total_mib"] - h1["mem_available_mib"] - base_used
        # reprise : 10 VM du palier
        sample = new[:10]
        pr, hib, hib_wall = [], [], []
        for vm in sample:
            api("POST", f"/vms/{vm}/pause"); t = time.time(); c, _ = api("POST", f"/vms/{vm}/resume")
            if c == 200: pr.append((time.time() - t) * 1000)
        for vm in sample:
            c, _ = api("POST", f"/vms/{vm}/hibernate")
            if c != 200: continue
            t = time.time(); ok, _ms = light(vm); w = (time.time() - t) * 1000
            g = api("GET", f"/vms/{vm}")[1]
            if ok and g.get("restore_ms") is not None: hib.append(g["restore_ms"]); hib_wall.append(w)
        # démarrage à ce niveau de charge : 5 créations en série, détruites ensuite
        boots, walls = [], []
        for _ in range(5):
            c, r, w = create()
            if "id" in r:
                boots.append(r.get("boot_ms") or 0); walls.append(w); api("DELETE", f"/vms/{r['id']}")
        row = {"palier": tier, "vm_en_marche": len(s1["vms"]), "echecs_creation": len(fails), "sessions_ok": len(sess) - len(bad),
               "sessions_total": len(sess), "session_s": summ([s[1] for s in sess]),
               "ram_hote_mib": used, "ram_hote_par_vm_mib": round(used / max(1, len(s1["vms"]))), "rss_mib": summ(rss), "rss_moy_mib": round(st.mean(rss)) if rss else None,
               "ram_dispo_mib": h1["mem_available_mib"], "cpu_hote_pct": round(cpu_host, 1), "load1": h1["load1"],
               "cpu_par_vm_pct": summ(cpu_vm), "cpu_moy_par_vm_pct": round(st.mean(cpu_vm), 2) if cpu_vm else None,
               "cmd_legere_ms": summ(lat), "cmd_legere_echecs": okc[1], "reprise_pause_ms": summ(pr),
               "reveil_hibernation_ms": summ(hib), "reveil_hibernation_bout_en_bout_ms": summ(hib_wall),
               "boot_ms": summ(boots), "creation_complete_ms": summ(walls), "disque_go": h1["disk_used_gb"]}
        results.append(row)
        log("RESULTAT", json.dumps(row, ensure_ascii=False))
        json.dump(results, open(os.path.expanduser("~/density-results.json"), "w"), ensure_ascii=False, indent=1)
        if h1["mem_available_mib"] < 12000 or len(new) < need * 0.8:
            log("arrêt de la montée : mémoire ou créations insuffisantes"); break
finally:
    log(f"nettoyage de {len(vms)} VM")
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda v: api("DELETE", f"/vms/{v}"), vms))
    log("FIN")
