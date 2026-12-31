- Resources > Vectors no longer says that deleting a collection failed when the collection may
  have been deleted (Qdrant gave no answer, a cut off or unusable one, or HTTP 408 or a 5xx).
  The page says that the delete is not confirmed, reads the list again and says whether the
  collection is gone or still listed; to try again you type its name once more. Nothing is
  sent a second time by itself. A delete that was refused or never sent clears the typed name
  too. A collection that is already gone (deleted in another tab, say) is reported as that,
  and leaves the list.
