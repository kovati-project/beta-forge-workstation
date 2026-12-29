- Models: **Cancel** on a download now asks first, and says what happens to the folder.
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
