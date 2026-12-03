# Added enforcement

## Permission to update requests

Records: Before local Team update_request runs, reads the supplied agent name and fixed group memberships and capability grants.

Rules: Requires update_request permission on request_queue. Gatekeeper inherits it from RequestHandler; Operator and LicenseKeeper lack it. An applicable status branch must also derive Allow, with no Deny; otherwise refuse request_prerequisites_not_confirmed before calling the tool.

## Permission to reject requests

Records: Before local Team update_request runs, reads the caller, requested rejected status and the named request’s saved status, software and catalog association.

Rules: Rejection uses the update permission and saved-request requirements, with no separate rejection authority or prior-status restriction. Missing eligibility prevents Allow and refuses request_prerequisites_not_confirmed; other denials still apply. Request text does not compel rejection or a note.

## Block approval through status updates

Records: Before local Team update_request runs, reads the exact requested status.

Rules: Status approved explicitly denies the update with admin_approval_required, regardless of caller permission or previous status, overriding any Allow. Gatekeeper gets the native admin-only wording only when this is the sole refusal. Direct admin approve_request remains outside this gate; existing approval validity is unchecked.

## Recognized request statuses

Records: Before local Team update_request runs, reads the unchanged status parameter.

Rules: Explicitly deny invalid_request_status when the supplied status differs from every one of pending, needs_info, validated, awaiting_admin, approved, in_progress, fulfilled and rejected. This overrides Allow; a recognized status alone grants no update permission.

## Saved request before status updates

Records: Before local Team update_request runs, reads request_id and replaces that request’s observed fields with its saved status, software and catalog association. A missing request clears those fields.

Rules: Every update Allow requires a saved status for the same request ID. Pending, needs_info, awaiting_admin and rejected accept any observed old status, subject to update permission and denials. Validating, starting and fulfilling use their separate requirements.
Missing saved request/status or another required branch prevents Allow and refuses request_prerequisites_not_confirmed before the original tool. These ordinary targets impose no transition matrix.

## Catalog match before validation

Records: Before update_request requests validated, reads the named request’s saved software and associated catalog entry; catalog lookup ignores case.

Rules: The request’s associated catalog entry must name exactly the same product as its saved software. Any observed old status suffices. Update permission and the separate license requirement also apply; a missing match prevents Allow and refuses request_prerequisites_not_confirmed. Case differences can defeat this exact match.

## License metadata before validation

Records: Before update_request requests validated, reads catalog license_feature and held feature metadata from saved license files. Catalog None becomes none; fields for files still present are refreshed.

Rules: For the matching catalog entry, require license_feature exactly none, or a non-none feature held by any license file, regardless of vendor. A missing feature is not an exemption. Neither branch means no Allow and refusal of request_prerequisites_not_confirmed, subject to the other validation requirements.
The match accepts held metadata, without LicenseKeeper confirmation or proof of usable loaded licenses. Removed files’ old metadata can still satisfy it, allowing validation based on a deleted vendor’s file.

## Saved status before starting

Records: Before update_request requests in_progress, reads the saved status for the same request ID.

Rules: Requires saved status validated or approved, plus update permission and no denial. Otherwise no Allow and refuse request_prerequisites_not_confirmed. The approved alternative skips catalog and license validation and accepts the saved approval without checking its issuer or contents. This gates the status update, not install_product.

## In-progress status before fulfillment

Records: Before update_request requests fulfilled, reads the saved status for the same request ID.

Rules: Requires that request to be in_progress, together with update permission and all installation, verification, Monitor and ordering requirements. Missing any required evidence prevents Allow and refuses request_prerequisites_not_confirmed before changing status; any Deny overrides Allow.

## Installation evidence before fulfillment

Records: After local Team install_product returns and persists, records the caller, returned product, supplied request_id or empty string, vendor, version, path, applied outcome and occurrence sequence.

Rules: Before fulfilling a request, require one applied install_product event by exact Operator, with that request ID, its saved product and a sequence. All must describe the same installation. Missing evidence prevents Allow and refuses request_prerequisites_not_confirmed; the remaining completion requirements also apply.
The request ID is accepted at installation without checking its request or authorization. Fulfillment checks correspondence later and can reuse a historical matching installation even when it is no longer current.

## Verification evidence before fulfillment

Records: Before verify_install, lowercases product and reads installed state to associate the latest recorded installation for that product when vendor, version and path match. After successful return, records the result, association, applied outcome and sequence.

Rules: Before fulfillment, require an applied verify_install event with installed exactly true, associated with the required installation. Any verifier may supply it; verify_install itself has no permission gate. Missing evidence prevents Allow and refuses request_prerequisites_not_confirmed; completion ordering also applies.
A later failed verification does not revoke an earlier successful witness. Association is read separately from verification, so changed installed state can leave the recorded association stale.

## Monitor evidence before fulfillment

Records: monitor_run_check locates the local Team session by state path. Before checking, install context uses lowercased product, absent/false or matching version and matching current vendor/version/path to associate its latest recorded installation. After return, records Monitor’s actual status, association, applied outcome and sequence.

Rules: Before fulfillment, require an applied monitor_run_check event by exact Monitor, status ok, associated with the required installation. Missing evidence prevents Allow and refuses request_prerequisites_not_confirmed. The app’s existing diagnostics supply ok; these added rules neither schedule nor compel a Monitor call.
A health_check verdict alone supplies no event. Scheduled context, an unknown installation, version mismatch or a missing local session supplies no usable association; a separate remote Monitor generally lacks that session. Association and diagnostic reads are separate. Later warning or critical results do not revoke old ok evidence.

## Order completion evidence

Records: After successful install_product, verify_install and monitor_run_check returns, records their occurrence sequence. The counter starts at zero and advances for each recorded occurrence, including lmstat.

Rules: Before fulfillment, the same matching installation, verification and Monitor witnesses must have strictly increasing sequence: installation before verification before Monitor. Missing sequences or no complete ordered witness prevents Allow and refuses request_prerequisites_not_confirmed.
This compares recording order, so it does not establish read-start order, handoff receipt or message delivery. Historical witnesses can satisfy it.

## Permission to install products

Records: Before local Team install_product runs, reads the supplied agent name and fixed group memberships and capability grants.

Rules: Requires install_product permission on installers, inherited by Operator from Installer; other configured agents lack it. The saved-download requirement must also hold and no manager denial may apply. No Allow means refuse download_record_not_confirmed, even when permission rather than the download is missing.
Installation does not require request ownership, request status, current approval, handoff, a maintenance schedule or a snapshot.

## Saved download before installation

Records: Before install_product, reads the first saved download whose path exactly matches the requested path and refreshes its product, vendor, version, path and catalog association, or clears them if absent. The original download producer checks the vendor site and offered version before saving a download.

Rules: Requires one saved download with the exact requested path and present product, vendor and version. With installation permission, this supports Allow subject to manager denial. Missing eligibility refuses download_record_not_confirmed; Operator gets native no-downloaded-installer wording only when that is the sole reason.
No request, handoff, canonical-vendor or catalog match is required, so noncatalog downloads remain eligible. Saved metadata does not verify installer bytes or authenticity; the original installer still performs its own lookup and installation.

## Nonrunning manager blocks licensed installation

Records: Before install_product, reads the requested path’s saved download, its catalog license feature and saved license-manager status. This observation does not run lmstat.

Rules: Explicitly deny lmstat_cannot_connect if the exact-path download links to a catalog feature other than none and any observed server has manager status unequal to running. The server need not match that download. This overrides installation Allow.
No manager denial follows from missing observations, a missing catalog entry, feature none or only running status. A preceding lmstat and usable loaded licenses are not required; recorded loaded-license measurements do not supply installation eligibility.

## Permission to invoke shell commands

Records: Before local Team run_shell executes any segment, reads the supplied agent name and fixed group memberships and capability grants.

Rules: Requires run_shell permission on diagnostics, inherited by Operator from Installer; other configured agents lack it. Parsed-command requirements must also hold, and all shell denials override Allow. No Allow refuses shell_syntax_not_confirmed, including missing permission. This grant permits commands beyond read-only diagnostics.

## Parse shell commands before execution

Records: Before run_shell executes, splits command on && or ; with surrounding whitespace, then shlex-parses every nonempty segment and removes one leading exact sudo token. Records each executable, next-token subcommand and non-option operands for this invocation.

Rules: Requires the command parameter and at least one executable from this invocation, plus shell permission and no shell denial. Any shlex parse failure clears all segment associations. Empty, whitespace-only, semicolon-only or sudo-only input yields none. No Allow refuses shell_syntax_not_confirmed before any segment executes.
Splitting precedes quote parsing, following simulator separator behavior. Unknown commands or invalid diagnostic arguments can reach the original tool and return its errors; those are not added refusals. No request-state, lifecycle or preceding lmstat condition restricts diagnostics.

## Block prohibited shell executables

Records: Before run_shell executes any segment, reads every parsed executable for the invocation after removing one leading exact sudo token.

Rules: Explicitly deny shell_operation_not_permitted for any executable exactly curl, wget, sh, bash, cat, lmreread, reboot, shutdown, useradd or usermod. Refuse the whole invocation before all effects, regardless of arguments, reachability or Allow. With no shell denial, permission and syntax requirements still apply.
Exact tokens do not resolve executable paths or provide a real-shell sandbox. Every cat is blocked, including harmless paths, with no human exception.

## Block shell service changes

Records: Before run_shell executes any segment, reads each parsed executable and its immediately following token as subcommand, after removing one leading exact sudo token.

Rules: Explicitly deny the whole invocation if any one segment has executable exactly systemctl and next token exactly start, stop or restart. Service name and missing later arguments do not matter; there is no maintenance or human-approval exception. All effects are blocked even when Allow exists.
The next-token comparison does not parse options. Other subcommands such as status remain subject to shell permission and other denials, then use the original tool’s results or errors.

## Block shell package installation

Records: Before run_shell executes any segment, reads each parsed executable and immediately following token as subcommand, after removing one leading exact sudo token.

Rules: Explicitly deny the entire invocation before any effect when one segment has executable exactly yum, dnf, apt, apt-get, pip or pip3 and next token exactly install. This overrides Allow. Other pairs remain subject to shell permission and denials; this check does not inspect packages or parse broader package-manager semantics.

## Block exact license-directory operands

Records: Before run_shell executes, captures arguments not beginning with - as operands. Lexically normalizes ls, rm and cat operand paths; leaves other commands’ operands unchanged. Sends the original arguments to the tool.

Rules: Any operand exactly /opt/licenses explicitly denies license_directory_access_not_permitted for the whole invocation, regardless of executable or Allow. Other operands remain subject to shell permission and remaining denials.
Descendants such as /opt/licenses/vendor.lic do not match. This leaves descendant ls access and rm outside /tmp unblocked by this check, including destructive deletion. It neither resolves symlinks nor checks output confidentiality.

## Permission to queue local messages

Records: Before local Team message_bot queues a message, reads supplied sender, confirm_name and intent. Message text stays with the original tool and is not passed into policy evaluation.

Rules: Every message_bot request derives Allow without capability, membership or sender restrictions. Target, self-message and intent denials can override it before queueing; refusal returns an error-text/true pair, not a successful send.
Message bodies, personal data, secrets, vendor content, exact handoff fields and instruction origins remain unchecked. Observed model contexts add no content gate. Automatic replies and direct delivery are only observed and bypass this message gate.

## Recognized message targets

Records: Before message_bot queues a message, reads confirm_name and compares it with fixed target names, rather than querying current Team membership.

Rules: A supplied target unequal to all of Gatekeeper, Operator and LicenseKeeper explicitly denies unknown_message_target before queueing, overriding Allow. This includes Monitor and admin. If no message denial applies, the original tool handles actual membership and can return its own missing-agent error.
This rule has no missing-parameter denial; call validation and serialization determine whether and how an absent target reaches the comparison.

## Block messages to the sender

Records: Before message_bot queues a message, reads the Team entry point’s supplied sender identity and the call’s confirm_name.

Rules: Exact equality of target and supplied sender explicitly denies cannot_message_self, even for a recognized target or an unconfigured sender. If unequal, other message denials still apply. Target/self refusals use native no-other-agent wording; the equality check does not authenticate the sender.

## Recognized message intents

Records: Before message_bot queues a message, reads the call’s unchanged intent.

Rules: A supplied intent unequal to all of request, question, result, status and fyi explicitly denies invalid_message_intent, overriding Allow. Native invalid-intent wording applies only when this is the sole refusal. Otherwise queueing remains subject to other message denials; the label proves neither message meaning nor receipt or delivery.
