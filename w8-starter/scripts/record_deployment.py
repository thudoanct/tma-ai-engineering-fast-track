"""Ghi sự kiện triển khai về trang Triển khai (Patch 08).

CI gọi sau khi deploy + kiểm tra sức khỏe xong. Mã ghi sự kiện lấy
từ biến môi trường DEPLOYMENT_RECORD_TOKEN (GitHub secret + biến
cùng tên trên Railway app), không ghi mã vào lệnh/file.

Chạy tay ví dụ (PowerShell):
  $env:DEPLOYMENT_RECORD_TOKEN = "<mã đã đặt trên Railway>"
  python scripts/record_deployment.py --url https://<staging> `
    --version "Tuần 8" --commit <commit> --branch week8 `
    --status success --log-url <link log CI>
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

STEPS = [
    ("lint", "Kiểm tra phong cách mã (ruff)"),
    ("test", "Kiểm thử tự động (pytest)"),
    ("eval", "Eval quy trình + bảo mật SEC"),
    ("secret_scan", "Quét bí mật trong mã"),
    ("dependency_scan", "Quét thư viện phụ thuộc"),
    ("build", "Đóng gói Docker image"),
    ("deploy", "Triển khai staging Railway"),
    ("health", "Kiểm tra sức khỏe sau triển khai"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Địa chỉ staging")
    parser.add_argument("--version", default="Tuần 8")
    parser.add_argument("--commit", default="")
    parser.add_argument("--branch", default="week8")
    parser.add_argument("--status", default="success",
                        choices=["running", "success", "failed"])
    parser.add_argument("--log-url", default="")
    parser.add_argument("--detail", default="CI ghi sau deploy + health")
    args = parser.parse_args()
    token = os.getenv("DEPLOYMENT_RECORD_TOKEN", "").strip()
    if not token:
        print("Thiếu DEPLOYMENT_RECORD_TOKEN; không ghi sự kiện.")
        return 2
    body = {
        "environment": "staging", "version": args.version,
        "commit_sha": args.commit, "branch": args.branch,
        "status": args.status, "detail": args.detail,
        "log_url": args.log_url,
        "steps": [{"key": key,
                   "status": "success" if args.status == "success"
                   else args.status,
                   "detail": label, "log_url": args.log_url}
                  for key, label in STEPS],
    }
    req = urllib.request.Request(
        args.url.rstrip("/") + "/deployment/events",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "X-Deployment-Token": token},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            print(f"Đã ghi sự kiện triển khai: mã {resp.status}")
            return 0
    except urllib.error.HTTPError as exc:
        print(f"Không ghi được sự kiện: mã {exc.code}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
