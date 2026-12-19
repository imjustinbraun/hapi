# Security

This repository is public. Treat every commit as published.

## Never commit

- Home Assistant tokens, or any other API token
- UniFi Protect stream aliases or RTSP URLs. A stream alias is enough to watch that camera from the local network
- Wi-Fi passwords, SSH private keys, or device passwords
- Calendar or task-board credentials
- Per-client websocket tokens
- Backups, diagnostic dumps, or packet captures from the home network

Use placeholders in examples, such as `HA_TOKEN` and `rtsp://protect.example:7447/<stream-alias>`.

Local addresses, MAC addresses, and remote-access URLs for a real installation do not belong here either. Document the shape of the network, not one house.

## What the software may do

- Read Home Assistant state and history.
- Read calendar events and task-board cards.
- Read a Protect RTSP stream on the local network.

It must not call Home Assistant services, change automations, change thermostats, write to the calendar or the task board, or change Protect settings. The displays are read-only. A Home Assistant user created for the server should be non-admin and read-only.

## Camera streams

Prefer the plain RTSP stream only on a trusted local network. Do not publish the stream port to the internet. Do not log stream URLs.

## Before a push

Check the diff for tokens, aliases, passwords, private keys, and addresses. If a secret is committed, rotate it. Deleting the file later does not remove it from git history.
