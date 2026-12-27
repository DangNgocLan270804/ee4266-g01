"""Luồng B (B-Q0 / B-Q1 / B-Q2): ESP32 nối thẳng broker qua NAT, không đụng tới bridge."""
import exp_common as ec


class MqttFlow:
    def __init__(self, cfg):
        self.cfg = cfg

    def precheck(self):
        pass                                             # nguồn và outbox rỗng = ESP32 ở state idle, run_steps đã kiểm tra

    def after_warmup(self):
        pass

    def drained(self):
        return True                                      # chỉ cần Server nhận đủ N

    def collect(self, run_dir):
        pass                                             # MQTT_EVENT_* đã nằm nguyên văn trong esp32_uart.log

    def meta(self):
        return {'mqtt': {'client_id': 'g01-esp32-1', 'path': 'xuyên NAT của Gateway, không qua bridge'}}


def run_exp(cfg):
    return ec.run_steps(cfg, MqttFlow(cfg))
