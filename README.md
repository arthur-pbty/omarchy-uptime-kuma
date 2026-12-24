# Uptime Kuma Control for Omarchy

Watch and steer your [Uptime Kuma](https://uptime.kuma.pet) from the Omarchy bar.
It also reads Vigie, the monitor I wrote to replace mine (its code is not
public), and tells them apart by itself: see [With Vigie](#with-vigie).

![Monitor list and details of one monitor](preview.png)

## Features

- **In the bar**: a quiet heart and how many monitors answer (`39/40`). It turns
  red, with the number of outages, only when something needs you.
- **Ignore a known outage**: it stops counting and stops alerting, and comes
  back to normal by itself as soon as the monitor answers again.
- **Notifications** for outages, recoveries (with how long it lasted) and
  certificates about to expire. Outages that start together are one
  notification, and a glitch that is over within ten seconds stays silent.
- **Outages first**, with the error and since when, then your monitors in
  folded sections: by group, else by tag, else by kind. Each section shows its
  last checks, uptime and response time.
- **Details** of a monitor: response time over 24 hours or 30 days, uptime,
  certificate, past outages with their length and error.
- **Actions**: open the service, pause or resume, put in maintenance for one
  hour. The ones that change something on the server ask for a second click.
- **Live**: changes arrive the moment the server sees them, with no polling.
- **Keyboard driven**: `/` search, `j`/`k` or arrows to move, `Enter` to open,
  `o` open the service, `m` ignore, `r` refresh, `Esc` back.
- Two-factor authentication, and servers with sign-in turned off.
- English and French.

## Requirements

- Uptime Kuma 2 (developed against 2.5), or Vigie 1.1.
- `python3` and a Secret Service keyring (`secret-tool`, GNOME Keyring), both
  standard on Omarchy.

## Install

From the marketplace, or with:

```sh
omarchy plugin add https://github.com/arthur-pbty/omarchy-uptime-kuma --enable
```

Click the heart in the bar and sign in with your Uptime Kuma address, username
and password.

## With Vigie

Give its address and its password, and leave the username empty. The panel is
the same, with what Vigie knows better:

- The marks are its last 24 hours, one per hour.
- An outage that another one explains, such as a site behind a router that is
  down, is shown as *affected* and says because of what. It does not count as
  one more outage, and is not notified on its own.
- Notifications come when Vigie sends its own message, about the same outages.
  `settleSec` is not used.
- There is no maintenance button: pause the monitor instead.

## Settings

`omarchy bar set arthur-pbty.uptime-kuma <key> <value>`:

| Key | Values | Default |
| --- | --- | --- |
| `barLabel` | `count` (39/40), `problems` (outages only), `none` | `count` |
| `hideWhenHealthy` | `On`, `Off` | `Off` |
| `groupBy` | `auto`, `group`, `tag`, `type`, `none` | `auto` |
| `notifications` | `On`, `Off` | `On` |
| `settleSec` | 0 – 600: how long to wait before notifying, to group outages | 10 |
| `certDays` | 0 – 90: certificate warning, 0 turns it off | 14 |

## Shortcuts

The widget answers `omarchy-shell arthur-pbty.uptime-kuma <method>` with
`toggle`, `open`, `close`, `show <name>`, `refresh` and `status`. None of them
changes anything on the server. For example, in `~/.config/hypr/bindings.lua`
or `bindings.conf`, bind a key to:

```
omarchy-shell arthur-pbty.uptime-kuma toggle
```

## Good to know

- Ignoring is local to this computer: the server still sends its own
  notifications. In Uptime Kuma, use a maintenance to silence those too.
- The one-hour maintenance is a real maintenance window in Uptime Kuma. It is
  deleted once over, or when you end it. Windows created elsewhere are never
  touched.
- A monitor whose checks stop arriving is shown as *Checking*, not as healthy.
- When the server itself cannot be reached, the heart is crossed out and the
  panel keeps the last known state. There is no notification for that, since a
  laptop away from home would get it all the time.

## Privacy and security

- The password is sent once to your server and never stored. The session token
  it returns is kept in your desktop keyring, never in a file or on a command
  line.
- That token has the same rights as your account: neither program has a
  read-only one. Changing your password revokes it. With Vigie, signing out here
  ends that session on the server as well.
- Monitor settings that can hold credentials (headers, request bodies, basic
  auth, connection strings) are dropped as they arrive.
- Files written, both with mode 600: `~/.config/omarchy/uptime-kuma/config.json`
  (address, username and which program answers there) and
  `~/.local/state/omarchy-uptime-kuma/state.json` (ids of ignored monitors and
  what was already notified).
- The plugin only talks to the server you sign in to. Certificates are checked,
  and plain `http://` is refused when the address really reached is outside
  your own network.
- Everything the server sends is size-limited and validated, and shown as plain
  text.

## How it works

One helper, `bin/uptime-kuma-daemon` (Python standard library only), holds a
single WebSocket to Uptime Kuma, the interface its own web page uses, or a
single request that Vigie answers as soon as something changes. The bar
exchanges lines of JSON with it and never waits on the network. With several
screens, every bar shares the same helper.

## Remove

```sh
omarchy plugin remove arthur-pbty.uptime-kuma
```

Sign out first (the last icon at the top of the panel) to remove the token from
the keyring.

## Development

```sh
node test/run.js
python3 test/test_helper.py   # against a small fake Uptime Kuma and a small fake Vigie
omarchy agent look plugin .
```

## License

MIT
