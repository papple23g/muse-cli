# Windows review client

From a pinned checkout of this fork, install into a dedicated Python environment
with `.\install.ps1 -Python C:\path\to\venv\Scripts\python.exe`. Use the same
dedicated Windows account for enrollment and for the process that runs reviews.
The pinned checkout fixes the client source. The installer resolves build and
runtime dependencies from the package index without a hash lock.

Select an existing side chat in your free personal Muse account and copy its
UUID from the web URL. In an interactive local terminal, run
`muse-review setup --thread <UUID>`. At the hidden prompt, enter only the value
of your own Muse session credential (`hatch_sess`). Treat it like a password.
Keep it out of T3 conversations, command arguments, environment variables and
scripts. Enrollment requires this value to be available to the operator.
The client does not open a browser profile or copy its cookie database.

Setup queries the account's chat list, checks that the UUID identifies a side
chat, closes the connection, then replaces the encrypted profile. Setup sends no
chat message. A rejected credential, unknown chat, or service failure preserves
the previous file. An earlier Windows review profile requires one new setup
before it can send, because its destination was never verified. Existing
upstream plaintext profiles, backups and browser storage are separate.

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

- The review client writes its session credential and chat UUID to
  `AppData\Local\MuseReview\profile.dpapi` under the current Windows profile.
  It uses current-user DPAPI and replaces the file atomically. The temporary
  file for this write contains ciphertext. Gateway tokens stay in process
  memory. The storage path requires the standard private local AppData folder
  on a fixed drive and rejects reparse points. Keep the normal per-user folder
  permissions. Shared or redirected profile storage is unsupported.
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
