- Settings > Stack Management: rolling back `authentik` also rolls back `authentik-worker`, and
  the confirmation question and the result now say so. `GET /api/stack/images` names such
  containers in the new `rolls_back_with` field.
