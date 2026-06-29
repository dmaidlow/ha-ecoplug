# EcoPlug for Home Assistant

A [HACS](https://hacs.xyz/)-installable Home Assistant integration for **ECO Plugs**
Wi-Fi outlets and timers (also sold as Dewenwils, WiOn, Woods, Workchoice, KAB, etc.).
Each discovered plug is exposed as an on/off **switch** with online/offline availability.

Primary target device: **ECO Plugs TM-050B** / Dewenwils pool-pump "Wi-Fi Smart Box"
(120–277 VAC, 2 HP), set up with the Eco Plug app.

The integration talks the local EcoPlug UDP protocol directly — no cloud, no account.
The bundled `pyecoplug` protocol library is vendored inside the integration, so there is
**no PyPI dependency** to install.

## What it does / doesn't do

**Provides**
- Relay on/off control and state (each plug → one `switch` entity).
- Automatic discovery of plugs on the local network.
- Online/offline availability (a plug that stops responding for ~30 s shows as
  *unavailable* rather than disappearing).
- Device info including a best-effort firmware/build id (`sw_version`).

**Does not provide**
- **Energy/power monitoring** — the TM-050B has no metering chip; it is a relay-only board.
- **Device-side timers / countdown / sunrise-sunset schedules** — these are app/cloud
  features with no local control path. Recreate them in Home Assistant instead (see
  [Scheduling](#scheduling-pool-pump-timers-dusk-to-dawn-etc) below) — it's more reliable
  and runs entirely locally.

## Supported protocols

ECO Plugs hardware uses one of two local protocols; this integration supports **both**
(default **Auto** tries each):

- **KAB** — newer/encrypted devices (e.g. the **TM-050B**). Devices broadcast encrypted
  beacons on UDP `10228`; commands go to UDP `1022` from source port `9090`. State is read
  passively from the beacons (no polling traffic to the device).
- **Legacy (FtNetManager)** — older plugs (Workchoice/WiOn/Woods). UDP broadcast on
  `5888`/`25`, replies on `8900`.

Not sure which you have? See the [reachability check](#first-time-reachability-check-recommended).

## Requirements

- Home Assistant **2024.11** or newer.
- Home Assistant must share an L2 network/VLAN with the plugs so it can receive their
  broadcasts (see [Networking](#networking--vlans) — this is the most common gotcha).
- Plugs must already be set up via the Eco Plug app. Once set up, the app is not needed.

## Installation (HACS)

1. HACS → ⋮ → **Custom repositories** → add this repo's URL, category **Integration**.
2. Install **EcoPlug**, then restart Home Assistant.
3. Settings → **Devices & Services** → **Add Integration** → **EcoPlug**.
4. In the dialog: leave **Protocol** on **Auto** (or pick KAB/Legacy). Leave the IP fields
   blank for a normal flat network, or set a **Source IP** / **Broadcast address** if your
   plugs are on a different VLAN (see [Networking](#networking--vlans)).
5. The flow probes for plugs; on success, switch entities appear as each plug is found.

> The integration is a single "discovery hub" — you add it once and it manages every
> plug it finds. New plugs added later (via the app) appear automatically.

## Networking & VLANs

Both protocols rely on **link-local UDP broadcast** that routers do **not** forward between
subnets, so Home Assistant must share an L2 segment with the plugs:

- **KAB** devices *broadcast* encrypted beacons to UDP `10228`; HA listens (no broadcast sent).
- **Legacy** discovery *sends* a broadcast to `5888`/`25` and listens for replies on `8900`.
  Linux sends that broadcast out its *default-route* interface, so on a multi-homed host it
  may leave on the wrong VLAN.

If no plugs are found and your HA host has an interface on the plugs' network, set in the
config flow (or later under the integration's **Configure** / options):

- **Source IP** — the HA host's IP on the plugs' VLAN (e.g. `10.30.0.9`). Pins the command/
  broadcast socket to that interface. (KAB beacon reception binds all interfaces and isn't
  affected, but commands and legacy broadcast benefit.)
- **Broadcast address** — optionally a directed broadcast for that subnet (e.g. `10.30.0.255`)
  for legacy discovery when limited broadcast doesn't reach.

Verify with `tcpdump` on the plugs' VLAN interface. If binding the source IP alone doesn't
redirect legacy egress (kernel/route dependent), use a directed broadcast or a
`udp-broadcast-relay` between VLANs.

If you use the **legacy** protocol, also allow **inbound UDP 8900** on the host firewall.

### First-time reachability check (recommended)

To see which protocol your plug speaks, packet-capture from a host **on the plugs' subnet**:

```bash
sudo tcpdump -ni <iface> 'udp and (port 5888 or port 25 or port 8900 or port 10228)'
```

- Periodic packets **from the plug on `10228`** → **KAB** (e.g. TM-050B). Use Auto or KAB.
- A reply on **`8900`** to a legacy broadcast → **Legacy**. Use Auto or Legacy.

Either way, **Auto** mode handles it — this is just for confirmation/troubleshooting.

## Scheduling (pool-pump timers, dusk-to-dawn, etc.)

The plug's built-in timers aren't locally controllable, but Home Assistant does this better:

- **Fixed schedules** — use the **Schedule** helper (Settings → Devices & Services →
  Helpers → Schedule), then an automation: *when the schedule turns on/off → call
  `switch.turn_on` / `switch.turn_off`*.
- **Countdown ("off in N minutes")** — a script with a `delay` then `switch.turn_off`.
- **Sunrise/sunset (dusk-to-dawn)** — an automation triggered by the native **Sun**
  integration (`sun` triggers with optional offsets) calling the switch.

These run locally and survive reboots, with no dependency on the vendor cloud.

## Notes / limitations

- State is **polled** (default every 30 s); a press of the physical button is reflected at
  the next poll, not instantly.
- `sw_version` is a best-effort decode of a field in the discovery beacon and is labeled as
  an opaque firmware/build id until confirmed against hardware.
- The vendored protocol library keeps the on/off control bytes byte-for-byte identical to
  the upstream `pyecoplug`, so control behavior matches the proven original.

## Credits & lineage

This is a near-complete rewrite. The Home Assistant integration and the KAB protocol
driver are new; the legacy (FtNetManager) protocol library is the original author's work.

- **Legacy protocol library** — [philburr/pyecoplug](https://github.com/philburr/pyecoplug),
  © 2016 philburr (MIT). `pyecoplug/discovery.py` and `pyecoplug/plug.py` are substantially
  his; this project is a derivative of that work.
- **KAB protocol** — reverse-engineered from
  [homebridge-plugins/homebridge-ecoplugs](https://github.com/homebridge-plugins/homebridge-ecoplugs)
  (`src/protocol/kab/`). The `kab.py` driver is a fresh Python implementation of that protocol.
- **Earlier Home Assistant component** — [gbealmer/pyecoplug](https://github.com/gbealmer/pyecoplug)
  was the starting point; the component has since been rewritten.

Licensed under the MIT License (see [LICENSE](LICENSE)).
