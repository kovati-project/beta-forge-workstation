- Admin > Users: when saving a user's name, email or active state worked but
  changing their groups then failed in Authentik, the error now says which
  fields were saved. It also says how many group changes were made, and
  whether the change that failed may have been made anyway: Authentik did not
  answer, or answered with a server error. It used to read as if nothing had
  been saved. After such an error the user list is read again, so the form
  shows what was saved.
