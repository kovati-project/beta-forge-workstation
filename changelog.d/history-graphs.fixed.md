- Monitor history graphs: a refresh that fails no longer removes them. They stay for up
  to 10 minutes with a note, and are read again after 10 seconds.
- Monitor history graphs: when one query fails, only its graph says so. The others of
  its group are drawn, and a screen reader hears which one is missing.
- Monitor history graphs: a GPU that stopped reporting has no current-looking value in the
  legend, but the time of its last one. Lines left out beyond four are named.
- Monitor history graphs: in the hour that comes twice when the clocks go back, times have
  their UTC offset.
