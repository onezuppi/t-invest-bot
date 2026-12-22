---
name: vps-docker-hardening
description: Audit and harden a Debian/Ubuntu VPS for running trading bots in Docker without disrupting existing services: key-only SSH, UFW, fail2ban, unattended-upgrades, swap, OS updates, and cleanup.
---

# VPS Security Hardening & Docker Prep

## 1. Read-Only Audit First
- Check OS, `free -m`, `df -h /`, `sshd -T | grep -E 'permitrootlogin|passwordauthentication'`, `~/.ssh/authorized_keys`, `ufw status`, `ss -tulpn`, and `docker ps -a`.
- Record every listening port and active container before changing firewall rules.

## 2. Hardening Baseline
1. **SSH (only if `authorized_keys` is non-empty):** Set `PasswordAuthentication no`, `KbdInteractiveAuthentication no`, `PermitRootLogin prohibit-password` (override `/etc/ssh/sshd_config.d/*.conf` if needed), validate with `sshd -t`, and reload `ssh`.
2. **UFW:** Allow `22/tcp` plus all active service ports from `ss -tulpn` / `docker ps`, then `ufw --force enable`.
3. **Brute-force & auto-updates:** Install and enable `fail2ban` (`sshd` jail) and `unattended-upgrades` (`/etc/apt/apt.conf.d/20auto-upgrades`).
4. **Swap:** If swap is `0` and disk free `> 2.5 GB`, create a `1G` `/swapfile` and add it to `/etc/fstab`.

## 3. Updates, Cleanup & Verification
1. Run `apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade -y`.
2. Clean unused artifacts safely (never touch running containers or volumes): `docker image prune -a -f`, `docker builder prune -f`, `journalctl --vacuum-time=7d`, `apt-get autoremove -y && apt-get clean`.
3. Verify via a fresh SSH session (`sshd -T`, `ufw status`, `fail2ban-client status sshd`, `free -m`, `docker ps`).
