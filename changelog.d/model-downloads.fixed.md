- Models: **Cancel** on a download now asks first. Cancelling the first download of a model
  deletes its whole folder, the files that had finished downloading included, and it used to
  do so without a word. When the folder was there before (an update of a model, or a resumed
  download) it is kept and only partly downloaded files are removed. The question, and the
  message afterwards, say which of the two applies. What is deleted has not changed.
- Models: downloading a Hugging Face repo that has its model only as GGUF files is now refused,
  with the reason. The GGUF files were skipped, the page reported "Download complete" and listed
  the folder as ready for vLLM, with no model in it. A folder without any model weights is now
  listed under **Not ready for vLLM** instead of **Ready for vLLM**.
- Models: a tab that was already open now shows a download that another tab or person starts,
  within about ten seconds, or at once when you switch back to it. It never did.
