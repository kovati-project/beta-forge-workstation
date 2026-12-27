- The GPU error alert (`GPUXidError`) could not fire: the GPU exporter starts a new series for
  each error code, and the rule only looked for a change within one series. It now fires, and its
  text names the GPU and the XID code.
- The full-disk alert, the storage chart and the Operations, Monitor and storage pages now count a
  disk the same way: space reserved for root counts as used. The alert could stay quiet with the
  chart above its 90% line. It can now fire earlier than before (with ext4's default 5% reserve, at
  what used to be 85%), and the used size and percentages in the dashboard can read higher.
- The Monitor page and the setup wizard showed the wrong disk: the one that holds Docker's files,
  not the data disk. They now show the data disk, and a dash when it cannot be read.
