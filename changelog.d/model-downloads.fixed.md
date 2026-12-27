- Models: **Cancel** on a download now asks first. Cancelling the first download of a model
  deletes its whole folder, the files that had finished downloading included, and it used to
  do so without a word. When the folder was there before (an update of a model, or a resumed
  download) it is kept and only partly downloaded files are removed. Files that had already
  finished stay, and have replaced old files of the same name, so after cancelling an update
  the model may not load until the download is completed (**Resume** under **Incomplete
  downloads**). The question, and the message afterwards, say which of the two applies. What
  is deleted has not changed.
- Models: when a cancelled download's folder cannot be deleted completely, the page now says so
  and what is left is listed under **Incomplete downloads**. It was reported as removed.
- Models: downloading a Hugging Face repo that has its model only as GGUF files is now refused,
  with the reason. The GGUF files were skipped, the page reported "Download complete" and listed
  the folder as ready for vLLM, with no model in it. A folder without any model weights is now
  listed under **Not ready for vLLM** instead of **Ready for vLLM**; registered (linked) models
  stay where they were, and unfinished downloads under **Incomplete downloads**. Files ending
  in `.GGUF` in capitals are skipped like `.gguf` ones.
- Models: a tab that was already open now shows a download that another tab or person starts,
  within about ten seconds, or at once when you switch back to it. It never did.
- Models: **Download for vLLM** under Browse Hugging Face also goes into a folder that has the
  suggested name in other upper and lower case, and both it and the repo form look again as the
  download starts, so a model is not downloaded a second time beside its folder. When the
  list of models cannot be read, the suggested name is used. A registered
  (linked) model is not suggested as a folder to download into. A name typed by hand is used as
  typed.
