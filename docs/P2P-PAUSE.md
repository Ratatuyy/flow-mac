# Temporary BitTorrent shutdown

Flow temporarily rejects BitTorrent sources and jobs, does not resume existing
BitTorrent jobs, and refuses to start or control its Transmission service. Other
transfer types remain available. Existing jobs and downloaded files are preserved.
These safeguards are deliberate and cannot be disabled in the interface or config.

On this Mac the `com.flow.manager.transmission` launchd service is also disabled
and stopped. Re-enabling P2P requires an explicit future code change and review of
network/provider rules, followed by an explicit launchd enable; no automatic
expiration or VPN rerouting is provided. Never enable it merely to bypass a
provider restriction. Torrents can upload pieces even before download finishes.
