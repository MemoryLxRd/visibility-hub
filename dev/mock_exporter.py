import random
import time
from http.server import HTTPServer, BaseHTTPRequestHandler

STATE = {
    "app_service": 1,
    "secondary_service": 1,
    "amn0_tunnel": 1,
    "backup_timestamp": int(time.time()) - 3600,
    "boot_time": int(time.time()) - (3 * 86400 + 5 * 3600),
    "amn0_rx_bytes": 1024 * 1024 * 50,
    "amn0_tx_bytes": 1024 * 1024 * 35,
}

CPU_STATE = {
    "last_ts": time.monotonic(),
    "idle": 1000.0,
    "user": 200.0,
    "system": 80.0,
}


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            now_mono = time.monotonic()
            dt = max(0.0, now_mono - CPU_STATE["last_ts"])
            CPU_STATE["last_ts"] = now_mono
            busy_ratio = random.uniform(0.15, 0.35)
            CPU_STATE["idle"] += dt * (1.0 - busy_ratio)
            CPU_STATE["user"] += dt * busy_ratio * 0.75
            CPU_STATE["system"] += dt * busy_ratio * 0.25

            cpu_vds1 = round(busy_ratio * 100.0, 2)
            cpu_vds2 = round(random.uniform(8.0, 25.0), 2)
            mem_total_vds1 = 2048 * 1024 * 1024
            mem_avail_vds1 = random.randint(850, 1200) * 1024 * 1024
            mem_total_vds2 = 4096 * 1024 * 1024
            mem_avail_vds2 = random.randint(1800, 2600) * 1024 * 1024
            disk_total_vds1 = 40 * 1024 * 1024 * 1024
            disk_avail_vds1 = 22 * 1024 * 1024 * 1024
            swap_total_vds1 = 1024 * 1024 * 1024
            swap_free_vds1 = random.randint(900, 960) * 1024 * 1024
            load1_vds1 = round(random.uniform(0.15, 0.85), 2)
            load5_vds1 = round(random.uniform(0.20, 0.65), 2)
            if STATE["amn0_tunnel"] == 1:
                STATE["amn0_rx_bytes"] += random.randint(50_000, 250_000)
                STATE["amn0_tx_bytes"] += random.randint(30_000, 180_000)
            handshake_age = random.randint(5, 45) if STATE["amn0_tunnel"] == 1 else 600

            metrics = [
                f'mock_node_cpu_usage{{node="vds-1"}} {cpu_vds1}',
                f'mock_node_cpu_usage{{node="vds-2"}} {cpu_vds2}',
                f'node_cpu_seconds_total{{node="vds-1",cpu="0",mode="idle"}} {CPU_STATE["idle"]:.4f}',
                f'node_cpu_seconds_total{{node="vds-1",cpu="0",mode="user"}} {CPU_STATE["user"]:.4f}',
                f'node_cpu_seconds_total{{node="vds-1",cpu="0",mode="system"}} {CPU_STATE["system"]:.4f}',
                f'node_memory_MemTotal_bytes{{node="vds-1"}} {mem_total_vds1}',
                f'node_memory_MemAvailable_bytes{{node="vds-1"}} {mem_avail_vds1}',
                f'node_memory_MemTotal_bytes{{node="vds-2"}} {mem_total_vds2}',
                f'node_memory_MemAvailable_bytes{{node="vds-2"}} {mem_avail_vds2}',
                f'node_filesystem_size_bytes{{node="vds-1",mountpoint="/",fstype="ext4"}} {disk_total_vds1}',
                f'node_filesystem_avail_bytes{{node="vds-1",mountpoint="/",fstype="ext4"}} {disk_avail_vds1}',
                f'node_memory_SwapTotal_bytes{{node="vds-1"}} {swap_total_vds1}',
                f'node_memory_SwapFree_bytes{{node="vds-1"}} {swap_free_vds1}',
                f'node_load1{{node="vds-1"}} {load1_vds1}',
                f'node_load5{{node="vds-1"}} {load5_vds1}',
                f'node_boot_time_seconds{{node="vds-1"}} {STATE["boot_time"]}',
                f'node_network_receive_bytes_total{{node="vds-1",device="amn0"}} {STATE["amn0_rx_bytes"]}',
                f'node_network_transmit_bytes_total{{node="vds-1",device="amn0"}} {STATE["amn0_tx_bytes"]}',
                f'node_systemd_unit_state{{node="vds-1",name="app.service",project="project-1",state="active"}} {STATE["app_service"]}',
                f'node_systemd_unit_state{{node="vds-2",name="secondary-app.service",project="project-2",state="active"}} {STATE["secondary_service"]}',
                f'node_network_up{{node="vds-1",device="amn0"}} {STATE["amn0_tunnel"]}',
                f'mock_vpn_interface_up{{node="vds-1",interface="amn0"}} {STATE["amn0_tunnel"]}',
                f'mock_vpn_handshake_seconds{{node="vds-1",interface="amn0"}} {handshake_age}',
                f'backup_last_success_timestamp{{project="project-1"}} {STATE["backup_timestamp"]}'
            ]
            body = "\n".join(metrics) + "\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        elif self.path.startswith("/toggle/"):
            target = self.path.split("/toggle/")[1]
            if target == "backup_overdue":
                now = int(time.time())
                is_overdue = (now - STATE["backup_timestamp"]) > 90000
                STATE["backup_timestamp"] = now - (3600 if is_overdue else 95000)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(f"Toggled {target} -> {STATE['backup_timestamp']}".encode("utf-8"))
            elif target in STATE and target != "backup_timestamp":
                STATE[target] = 0 if STATE[target] == 1 else 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(f"Toggled {target} -> {STATE[target]}".encode("utf-8"))
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 9100), MetricsHandler)
    print("Mock Exporter running on http://127.0.0.1:9100/metrics ...")
    server.serve_forever()