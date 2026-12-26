- Sizes that are counted in steps of 1024 are labelled KiB, MiB, GiB and TiB (#730
  follow-up): the storage API's `*_human` fields (`api/storage.py`), the backup list's
  `size` (`api/backup.py`) and the model download progress on the Models tab. Sizes
  that are decimal (`/ 1e9`, such as Operations' disk health) still say GB. The
  Dashboard help describes the RAM tile as used vs. total in GiB instead of "of 512 GB".
  The troubleshooting runbook says how to start Dify again after a reboot when
  `DIFY_AT_BOOT` is not set, and a test pins that phase 10 asks to import only
  dashboard 893 by hand (the GPU and Node Exporter Full dashboards are provisioned).
