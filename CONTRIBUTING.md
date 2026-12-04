# Contributing to OpenDBO Agent

1. Fork the repository and work on a branch.
2. Open an issue or describe the map, action, reference version, and steps to reproduce in your pull request.
3. Run `py -3 -B -m unittest discover -q` from the repository root. List any scenarios you also verified on a test server.
4. For changes to the protocol, movement, or inventory, cover applicable cases such as a lost acknowledgement, a different target or instance, and a late response.
5. Use dedicated test accounts and disposable characters in your own test environment. When sharing evidence, include the result and remove credentials, account identifiers, packet captures, personal paths, and game data.

## Open areas of work

- Keep hunting within a stable area and switch sectors when nearby targets have been exhausted.
- Connect Zeni and item collection to the native session. Confirm compatible equipment upgrades, return the previous item to the inventory, and preserve quest items.
- Support more objective types and validate dashboard controls for the native session.
- Port the integration modules to a pinned public OpenDBO revision and document the build results.
