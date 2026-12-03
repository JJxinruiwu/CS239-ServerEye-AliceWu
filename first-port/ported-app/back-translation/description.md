# Added enforcement

## Other status updates

Records: Before update_request, read its bound request_id and status, fixed portal-mcp identity, group membership and saved request/catalog/license observations. Pass note unchanged. Only after confirmed success, record applied and the returned request ID/status, and refresh saved status. Original ToolError records no success.

Rules: Derive Allow for update_request when the principal belongs directly or through nested groups to PortalService and a supplied status differs from all three of approved, validated and fulfilled. This covers pending, needs_info, awaiting_admin and unknown tokens; rejection and starting are described separately. Execute only with Allow and no Deny for the call; otherwise refuse before execution.
Any previous status, including the same status, qualifies. No saved request, approval, ownership or evidence is required. The app still validates the status before looking up the request: unknown tokens and missing requests reach its original errors rather than added refusals. Accepted updates write status, history and audit.
This permission checks neither transition arrows nor note content. Direct request updates bypass the wrapper, and another process can change saved state between observation and execution.

## Reject a request

Records: Before update_request with status rejected, read the requested status, request_id and fixed portal-mcp identity. No human identity or saved approval supplies this branch. Only after confirmed success, record applied and the returned request ID/status, and refresh saved status.

Rules: A rejected update uses the shared permission and before-effect Allow/no-Deny gate under Other status updates. It adds no rejection-specific requirement. The app still checks that the request exists and can return its original lookup error.
Rejection requires no reviewer role, explanation, ownership or prior status. Direct request updates remain outside this gate.

## Mark work in progress

Records: Before update_request with status in_progress, read the requested status, request_id, fixed portal-mcp identity and saved status. Only after confirmed success, record applied and the returned request ID/status, and refresh saved status.

Rules: An in_progress update uses the shared permission and before-effect Allow/no-Deny gate under Other status updates. Any existing request can reach the update; the app retains its original argument and lookup errors. Saved status does not affect this permission.
No current approved or validated status is required. Starting work establishes no human approval and grants no install_product permission; that call has its own gate. Direct request updates bypass this restriction.

## Refuse service approval

Records: Before update_request, read its request_id/status and fixed portal-mcp identity. Exact-ID lookup supplies the saved request status, lowercased product and version, or no selected fields if absent. Confirmed successful earlier updates supply applied events with returned request ID/status. Refused calls record no applied event.

Rules: For a PortalService update requesting approved, derive Deny if any observed object carries the exact requested request ID and any status. The object needs no particular type or current status; an earlier successful update can qualify after the saved request disappears. Deny overrides Allow. Without such an object, refuse for no_explicit_allow: approved has no Allow branch.
Refuse before updating, including unknown IDs, without reaching the app's missing-request error. Return explicit_deny when Deny holds. Expose the fixed approval reason only when the fresh public snapshot contains request_id and that reason is the sole native denial reason; otherwise reasonCodes is empty, including history-only denial.
This blocks approval through the service wrapper. Admin-script, console and direct request updates bypass it; those approval paths receive no added human-authentication requirement.

## Validate with a null feature

Records: Before update_request, read its request_id/status, fixed portal-mcp identity and matching saved request. Lowercase the request product; find the first catalog product case-insensitively, preserve its spelling and encode feature=None as null. Missing entries supply no fields. After confirmed success, record applied and returned request ID/status.

Rules: For a PortalService update requesting validated, derive Allow when any object has the exact requested request ID, any status and a product, and any object has exactly that product and feature null. Both matches are required; the objects need no particular type and may be the same object. Apply the Other status updates Allow/no-Deny gate. Missing matches yield no_explicit_allow, even for already approved or validated requests.
Exact product spelling controls the match, so preserved mixed-case catalog spelling can fail against the lowercased request. A literal feature string null also qualifies. Non-null licensed features provide no permission even with genuine license-file evidence. No license-validity, version, vendor, approval or expiry condition narrows the match.
Matching is not restricted to current catalog entries or file-origin evidence: retained catalog observations and other matching objects can qualify, including after the request product changes. Only the selected product's catalog snapshot is refreshed. State may change before execution, and direct request updates bypass the condition.

## Refuse portal fulfillment

Records: Before update_request, read its request_id/status and refresh request/catalog/license-file observations. After completed verify_install or monitor_run_check calls, producers record the examined installation, installed result or Monitor verdict in their own sessions, including installed=false or non-ok results. Refused fulfillment records no applied update.

Rules: Every wrapped update_request requesting fulfilled lacks Allow and is refused before status, history or audit changes with no_explicit_allow. This includes repeated fulfillment and unknown request IDs; the app's missing-request error is not reached. Saved status, installation and verification or Monitor results cannot enable fulfillment.
There is no successful completion branch or enforced completion-evidence requirement. The examined installation does not identify the current installation at closure, and producer observations do not cross MCP/Monitor processes. Direct request updates can still set fulfilled outside this gate.

## Refuse the wrapped installer

Records: Before install_product, read fixed server-mcp identity, actual path and request_id, defaulting to an empty string. Exact-path download lookup supplies product/vendor/version/path; observe that product's catalog, installed identity and served-license details, including days left. Successful lmstat calls separately record results after return.

Rules: No install_product Allow or Deny branch exists; all business clauses concern update_request. Refuse every wrapped installer call with no_explicit_allow before invoking the installer, regardless of ServerService membership, download match, catalog feature, request ID or current approval. The app's missing-download error is not reached.
No positive licensing, capacity or approval gate is implemented. Observed license details and earlier lmstat results cannot enable installation or establish current served-license state. Post-success installation recording cannot grant permission.
Only the wrapped installer is refused. Direct installation calls can write installed state, and run_shell can install packages or run remote installer scripts outside this gate. Shell tracing records reported effects after execution and cannot prevent those software changes.
