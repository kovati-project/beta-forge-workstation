- The GPU error alert (`GPUXidError`) could not fire: the GPU exporter starts a new series for
  each error code, and the rule only looked for a change within one series. It now fires, and its
  text names the GPU and the XID code.
