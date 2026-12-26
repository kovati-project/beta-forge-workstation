- Monitor > Traces: the Model column was always empty, the score column always a
  dash, and "Filter by model" filtered nothing, because Langfuse's list of traces
  has no model and no score values. The columns are now Name (the name of the
  trace) and Scores (how many it has), and the filter is by name: type the whole
  name, part of it finds nothing. The two token columns, which were always a dash
  for the same reason, are gone.
