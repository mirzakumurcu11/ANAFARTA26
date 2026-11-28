#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
route_pc_relay.py — Dedicated Route PC Video Forwarding Relay Service

This script runs ONLY on the Route PC.
It receives the local MPEG-TS / UDP stream sent by Jetson over the LAN (192.168.1.x / Multicast 235.10.10.10)
and forwards it as a direct UNICAST UDP stream out of interface 10.0.0.165 directly to Server 10.0.0.10.

CRITICAL NETWORK GUARANTEE:
- NO broadcast or multicast packets are sent over the 10.0.0.x competition network.
- Uses strict unicast target (10.0.0.10) bound to local interface (10.0.0.165).
"""

import sys
import argparse
import gi

gi.require_version('Gst', '1.0')
from gi.repository import Gst, GLib

def build_pipeline(input_ip, input_port, server_ip, server_port, route_pc_ip):
    # Check if input IP is multicast
    is_mcast = input_ip.startswith("224.") or input_ip.startswith("235.") or input_ip.startswith("239.")
    
    if is_mcast:
        src_elem = f"udpsrc address={input_ip} port={input_port} auto-multicast=true"
    else:
        src_elem = f"udpsrc port={input_port}"

    pipeline_str = (
        f"{src_elem} buffer-size=2097152 ! "
        f"tsparse set-timestamps=true alignment=7 ! "
        f"udpsink host={server_ip} port={server_port} bind-address={route_pc_ip} sync=false qos=false async=false"
    )
    return pipeline_str

def main():
    parser = argparse.ArgumentParser(description="Route PC Unicast Video Relay Service")
    parser.add_argument("--input-ip", default="0.0.0.0", help="LAN Input IP to bind for Jetson stream (default: 0.0.0.0)")
    parser.add_argument("--input-port", type=int, default=10025, help="LAN UDP Port from Jetson (default: 10025)")
    parser.add_argument("--server-ip", default="10.0.0.10", help="Hakem Server IP (default: 10.0.0.10)")
    parser.add_argument("--server-port", type=int, default=10025, help="Server Video UDP Port (default: 10025)")
    parser.add_argument("--route-pc-ip", default="10.0.0.165", help="Route PC WAN Interface IP (default: 10.0.0.165)")
    
    args = parser.parse_args()

    Gst.init(None)

    pipeline_str = build_pipeline(args.input_ip, args.input_port, args.server_ip, args.server_port, args.route_pc_ip)
    print("=" * 80)
    print("ROUTE PC UNICAST RELAY STARTED")
    print(f"  LAN Input        : UDP {args.input_ip}:{args.input_port}")
    print(f"  WAN Interface    : {args.route_pc_ip}")
    print(f"  Server Target    : UNICAST UDP {args.server_ip}:{args.server_port}")
    print("=" * 80)
    print(f"GStreamer Pipeline: {pipeline_str}\n")

    try:
        pipeline = Gst.parse_launch(pipeline_str)
    except Exception as e:
        print(f"Failed to create pipeline: {e}", file=sys.stderr)
        sys.exit(1)

    pipeline.set_state(Gst.State.PLAYING)

    loop = GLib.MainLoop()
    try:
        loop.run()
    except KeyboardInterrupt:
        print("\nStopping Route PC Relay...")
        pipeline.set_state(Gst.State.NULL)

if __name__ == "__main__":
    main()
