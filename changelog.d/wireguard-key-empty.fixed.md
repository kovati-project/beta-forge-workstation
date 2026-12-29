- A power cut while the WireGuard private key was being created could leave an
  empty or partial key file, and the wizard's network step then answered 500
  until the file was deleted. The file now gets its name only when it is
  complete, and an empty or blank key file is treated as no key.
