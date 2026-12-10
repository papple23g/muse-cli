# Windows review client

From a pinned checkout of this fork, install into a dedicated Python environment
with `.\install.ps1 -Python C:\path\to\venv\Scripts\python.exe`. Use the same
dedicated Windows account for enrollment and for the process that runs reviews.
Only sign in to the intended Muse account in that user's Firefox. In Muse, select
an existing side chat dedicated to reviews and copy its UUID from the web URL.
In an interactive terminal, run `muse-review setup --thread <UUID>`.
Enrollment uses the fork's existing Firefox sign-in reader. It replaces the
protected profile after a successful enrollment. Existing upstream profiles,
backups and cached tokens are separate; review their retention if migrating.

For T3 or another local caller, fix the executable to the installed
`muse-review.exe` and the arguments to `ask`. Send the selected question or
diff as UTF-8 on standard input. For example, in PowerShell 7:

```powershell
'Review the following proposed change for edge cases.' | muse-review ask
```

The command accepts one prompt (up to 128 KiB) and writes a JSON answer.
`--wait` sets the reply wait to 1–600 seconds (default 90). A timeout returns
`unconfirmed` and exit code 4. A connection failure can also leave delivery
uncertain. Check the bound chat before resending. The client never resubmits a
prompt. Use that side chat exclusively for this runner during a review: another
writer or a late response can make reply attribution ambiguous. One local review
at a time can use a profile. This executable speaks stdin/stdout, not ACP. An ACP
adapter should invoke this fixed command, pass only user-selected text, and treat
the response as data.

## Trust boundaries

- The only persistent review credential is a current-user DPAPI-protected blob
  under `%LOCALAPPDATA%\MuseReview`. Credentials and the selected thread are
  replaced atomically. Temporary files contain ciphertext. The short-lived
  gateway tokens stay in memory. The client does not read the upstream plaintext
  profile, cache replies, or check for updates.
- Anyone able to run arbitrary code as the enrolled Windows user can use that
  user's DPAPI keys. Keep the profile out of sync and backup locations. Install
  the runner under a dedicated OS identity or in an isolated VM when T3 or
  other processes can run arbitrary shell commands. Removing the local profile
  stops this client. Invalidate the web session separately if it was exposed.
- The local command accepts review text. Muse still receives that text and acts
  with its account's existing permissions. Configure connector and web approvals
  in Muse and disable unneeded remote shell access there. A prompt asking for a
  review cannot enforce read-only behavior in the cloud.
- A new review profile cannot invalidate plaintext credentials from an older
  installation. This fork uses the same unofficial service protocol; successful
  offline tests do not establish account availability or server behavior.
