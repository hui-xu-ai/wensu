# Connecting to DeepSeek Harness

Two transports are supported. Both expose the same seven tools: `search`, `detail`,
`detail_many`, `export`, `page_read`, `snapshot`, `status`.

`status` carries what an integration needs to decide before spending anything: `version`
(the package), `bridge_protocol`, `channel_capabilities` / `detail_capabilities` (what each
endpoint can actually fill), `quota_remaining`, `cooldown_until`, `action_cost` (the price
of each action, per channel — one unit is one network action), and
`browser_profile.extension_version` / `extension_version_mismatch`: the extension copy the
browser loads versus this build. A mismatch (`true`) means the copied assets are older than
the package — run `wensu setup`, then reload the extension.

## DSH bundle (recommended when the client is DSH)

Install `@hui-xu-ai/dsh-wensu` from the plugin market (or through `plugin_manager`);
it is a config-only bundle that mounts `@deepseek-ai/dsh-mcp-client` for you.

**Since 0.20.6 the DSH runtime supplies the MCP client.** The bundle does not declare a private
`@deepseek-ai/dsh-mcp-client` dependency; its patch inserts the `mcp-scholar-search` row and
DSH loads it with the client shipped in that runtime. `engines.dsh` is a bounded range:
`^0.3.0-rc.4 || ^0.4.0-rc.2` since 0.20.7 accepts rc.4 and later 0.3 releases, plus rc.2 and
later 0.4 releases, and excludes the next major. Other host release lines are not declared
compatible.
The same range semantics (with prereleases) are used by DSH and `scripts/check-bundle-compat.py`.
Eligibility is not activation: check that the row is active and the tools work. Old releases
through 0.20.5 declared a private client pinned to one DSH build; only those old releases need
the per-build pin. If the Host version or a real client contract changes, re-check and adapt.

`wensu` must still be on the PATH of the DSH process. Tools show up as
`mcp__wensu__{search,detail,detail_many,export,status}`.

## stdio

```jsonc
{
  "mcpServers": {
    "wensu": {
      "command": "wensu",
      "args": ["serve", "--transport", "stdio"]
    }
  }
}
```

## HTTP (loopback + token)

Start the server locally:

```bash
wensu serve --transport http --host 127.0.0.1 --port 8765
```

On first start a random token is written to
`%LOCALAPPDATA%\scholar-search\http-token`. The client must send:

```
Authorization: Bearer <token>
```

Register it as a streamable HTTP MCP server pointing at
`http://127.0.0.1:8765/mcp`.

Why a token: the port is visible to every local process, and a browser page can
attempt DNS rebinding. The token plus a `Host` header check keeps other local
software from spending your quota or reading your search history. It is not an
account credential and carries no personal data.

## Notes

- The server never binds to `0.0.0.0`.
- No CORS headers are sent.
- `status` reports login state, institution, cooldown, and remaining quota.
- If a risk signal fires, every tool returns `blocked` with
  `action_required: manual_verification`; nothing is retried automatically.
