"""Tự kiểm tra kế hoạch và các chốt chặn cấu hình, không cần phần cứng:  python3 test_scripts.py"""
import run_test as r


def refused(**k):
    old = {n: getattr(r, n) for n in k}
    vars(r).update(k)
    try:
        r.single_cfg()
    except ValueError:
        return True
    finally:
        vars(r).update(old)
    return False


vars(r).update(N=200, WARMUP=10, DRAIN=120, TAIL=30, E5_CUT_AT=60, E5_DURATION=60, PROTO="coap", COAP_MODE="con", E5_MODE="",
               WIFI_BOTH="", WIFI_OUT="", WIFI_IN="", UP_BOTH="", UP_OUT="", UP_IN="", RUN_NAME="demo_1")
plan = [b for k in (1, 2, 3) for b in r.session_plan(k)]
assert len(plan) == len(set(plan)) == 67 and plan == [b for k in (1, 2, 3) for b in r.session_plan(k)]
assert [sum(r.matrix_cfg(b, b)["proto"] == "mqtt" for b in r.session_plan(k)) for k in (1, 2, 3)] == [14, 14, 11]
c = r.matrix_cfg("E5-A-BQ1-r2", "E5-A-BQ1-r2-t2")
assert (c["mode"], c["e5"]["mode"], c["drain"], c["run"]) == ("qos1", "down", 180, "E5-A-BQ1-r2-t2")
assert not refused() and not refused(RUN_NAME="E2-L10-ACON-r1", WIFI_BOTH="loss 10%")
assert refused(RUN_NAME="E2-L10-ACON-r1", WIFI_BOTH="loss 20%")          # tên một đằng, điều kiện một nẻo
assert refused(RUN_NAME="E1-ACON-r1", N=30)                              # cấu hình demo lọt vào ma trận
assert refused(WIFI_BOTH="loss 10%", WIFI_IN="loss 5%") and refused(E5_MODE="down", UP_OUT="loss 5%")
assert refused(E5_MODE="down", N=30) and refused(UP_OUT="reorder 25% 50%") and refused(UP_OUT="delay 50ms distribution normal")

# E6: e6_gateway.py
import e6_gateway as g                                                    # noqa: E402


def e6(**k):
    old = {n: getattr(g, n) for n in k}
    vars(g).update(k)
    try:
        return g.make_cfg()
    except ValueError:
        return None
    finally:
        vars(g).update(old)


c = e6(TEN_LUOT="E6-L10-r1-t2", WIFI_NETEM="loss 10%", KIEU_TEST="chuan_100")
assert c["cell"] == {"exp": "E6", "cond": "L10", "rep": 1} and c["netem"] == {"wifi_out": "loss 10%", "wifi_in": "loss 10%", "up_out": "", "up_in": ""}
assert e6(TEN_LUOT="E6-L0-r1", WIFI_NETEM="")["cell"]["cond"] == "L00"
assert e6(TEN_LUOT="E6-FUNC-r1", KIEU_TEST="kiem_thu_5_case", WIFI_NETEM="")["cell"] == {}      # không lẫn vào kết quả E6
assert not e6(TEN_LUOT="E6-L10-r1", WIFI_NETEM="") and not e6(TEN_LUOT="E6-L0-r1", WIFI_NETEM="", SO_LENH=20)
assert not e6(TEN_LUOT="E6-L20-r1", WIFI_NETEM="loss 20%") and not e6(CHO_SERVER_XONG_GIAY=300)
print("OK")
