- "Last Updated" on the Operations page was off by the browser's UTC offset: the
  API sent its UTC times without a zone. The health, services and diagnostics
  timestamps and the file modification times of the storage browser now end
  in `Z`.
