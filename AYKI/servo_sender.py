import json
import socket
import time
from typing import List, Tuple


class ServoSender:
    CHANNELS = {
        "yaw_p": 10,
        "yaw_i": 16,
        "alt_p": 9,
        "alt_i": 15,
        "speed_p": 8,
    }

    def __init__(self, target_ip: str = "127.0.0.1", target_port: int = 37007):
        self.target_ip = target_ip
        self.target_port = target_port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send_single(self, channel: int, pwm: int) -> None:
        payload = {
            "channel": int(channel),
            "pwm": int(pwm),
            "timestamp": int(time.time() * 1000),
        }
        self._send_payload(payload)

    def send_all(self, yaw_p: int, yaw_i: int, alt_p: int, alt_i: int, speed_p: int) -> None:
        # Eski protokol: her kanal ayrı {channel, pwm} paketi (YKI uyumu).
        # QThread.msleep() YOK — UDP sendto non-blocking, UI blokajsız.
        packets: List[Tuple[int, int]] = [
            (self.CHANNELS["yaw_p"], yaw_p),
            (self.CHANNELS["yaw_i"], yaw_i),
            (self.CHANNELS["alt_p"], alt_p),
            (self.CHANNELS["alt_i"], alt_i),
            (self.CHANNELS["speed_p"], speed_p),
        ]
        for channel, pwm in packets:
            self.send_single(channel, pwm)

    def _send_payload(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.sock.sendto(data, (self.target_ip, int(self.target_port)))

    def close(self) -> None:
        self.sock.close()

