- `NetworkInterfaceDown` no longer depends on guessed interface names (`eth0`, `eno1`): it
  fires for any physical NIC that was up in the last 24 hours and has been down for 2
  minutes. Unused ports and virtual devices do not alert.
- Prometheus now scrapes Alertmanager, with two new alerts:
  `AlertmanagerNotificationsFailing` and `AlertmanagerConfigReloadFailed`.
