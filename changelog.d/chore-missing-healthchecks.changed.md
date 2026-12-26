- Open WebUI, SearXNG, Kohya, Unsloth, Label Studio and JupyterLab have compose healthchecks
  with long start periods, so a slow start is not reported as a failure. They take effect
  when the containers are recreated. Axolotl, a batch job, has none. Right after SearXNG is
  started, the setup wizard's stack check reports it as `starting` until its first probe
  passes (about 30 s).
