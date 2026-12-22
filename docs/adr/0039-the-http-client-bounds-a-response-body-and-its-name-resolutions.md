# 0039. The HTTP client refuses a response body above a limit of the caller's host, 4 MiB unless `NEOLITH["REMOTE_REPLY_MAX_SIZE"]` says otherwise, and runs at most four resolutions of one origin's name at a time

- **Status:** Proposed
- **Date:** 2026-12-22
- **Narrows:** [0008](0008-typed-contract-errors-in-both-modes.md) (one sentence of Decision 2; Decision 3 here), [0033](0033-eight-points-of-the-http-transport-settled-for-0-1.md) (three sentences of Decision 6, Decision 3 here; one sentence of Decision 1, Decision 4 here) and [0028](0028-the-http-transport-uses-the-standard-library-only.md) (one sentence of the response table's framing row and the sentence under that table, Decision 2 here; two sentences of Decision 2 on name resolution, Decision 5 here). When this record is accepted, each gains `Narrowed by 0039 (Decision k)` under its status (D2); nothing else in them changes.
- **Settles:** 0028 open question 1, "A limit on the size of a reply or an error body".
- **Leaves unchanged:** every requirement of the specification, CNF-1, HTTP-19, HTTP-40 and TRN-18 among them, and spec 01's kinds table; [0014](0014-pluggable-connector-transports.md)'s `OPTIONS`, which stays exactly `{"url": ...}`; [0031](0031-a-contract-version-is-routed-by-single-unless-local-first-is-named.md)'s rule for moving a call; every byte a caller writes and a provider answers; the in-process transport. One requirement is added, and one sentence of prose changes in each of spec 02 and spec 06 (Decision 7).

The requirement this record adds is named `HTTP-new-r1` until the pull request that adds it numbers it (P5).

## Context

Two limits of the HTTP transport's client were decided for 0.1. Both now have a measured cost (#251).

### The size of a response body

0033 Decision 6 reads: "The client reads a reply, and an error body, in full (0028 open question 1). It sets no bound in 0.1." It gives three reasons. "The in-process transport hands on a reply of any size, so a bound over HTTP alone would add another outcome that only the HTTP transport has". "The provider is one the deployer configured, whose host the call authenticates to, and the call's deadline bounds how long the reading takes." And: "A bound needs a kind: spec 01 has none for "too large", and `internal` or `unavailable` would each say something else." 0028's open question 1 left the limit "for a later record with a measured need".

Measured on 0.1.2, through `connect()` against a provider that sends a large reply:

- a 64 MiB reply with `Content-Length` took the caller's peak memory from 54 MiB to 247 MiB, about three times the body;
- the same reply chunked took it from 54 MiB to 185 MiB, about twice the body;
- a declared `Content-Length` of 10 GiB is not refused when the header section is read. Only the deadline ends the call, and a call with no deadline has none.

So the deadline bounds the time a caller spends reading, and nothing bounds the bytes. A provider that is broken, taken over, or simply not the host the url was meant to name can make a caller's host hold as much memory as the network delivers before the deadline. That host serves other requests in the same process.

Every other part of a response is already bounded: a status line, a field line and a chunk-size line at 65536 bytes, a header or trailer section at 100 fields, interim responses at 5, a `Content-Length` at 18 digits (0028, the response table). The body is the one part with no bound.

The other direction has one. A provider's host refuses a request whose `Content-Length` is above its body limit, before it reads the body, with `invalid_argument` (spec 03, HTTP-40; [0011](0011-the-host-serves-contract-endpoints-itself.md) row 12). In django-neolith that limit is Django's `DATA_UPLOAD_MAX_MEMORY_SIZE`, 2621440 bytes unless the deployer sets another. 0033 Decision 1 placed that refusal on the HTTP transport alone, and refused "One limit for both modes" because "it would refuse in-process calls that succeed today, for a limit that guards a network server's memory".

The specification gives `internal` the meaning "The provider failed, its reply or error could not be read, or the caller's host could not form the call's principal" (spec 01). Two rules say when a body cannot be read. For a success response: "Any other success response, and one whose body is not a valid reply, fails the call with `internal` (TRN-18)" (HTTP-19). For any other: "A body that is not UTF-8, or is nested deeper than the caller's JSON reader admits (RFC 8259, sections 8.1 and 9; CON-52), is not JSON text to the caller, so it carries no neolith error body" (spec 03), and a non-success response with no neolith error body is `unavailable` (HTTP-19). CON-52 is a limit of the receiver's own reader, and it already decides an outcome.

0008 Decision 2 states the same split from the transport's side: "A transport failure surfaces only as one of those two. A reply or an error that arrives but does not validate against the contract surfaces as `internal`, apart from an error of a kind the caller does not know (Decision 5)." It names validation as the one reason a reply that arrives is `internal`.

### Name resolutions in flight

0028 Decision 2 runs `socket.getaddrinfo` in a new daemon thread, so that the deadline can end the wait. Calls to one origin share the resolution in flight. "When every call waiting on a resolution stops waiting before it ends, the pool forgets it: the next call starts its own, and the forgotten thread runs to its end with its result unused." The record chose this over Go's rule on purpose: "Go's `ForgetUnshared` forgets a lookup only when no other call joined it, so in Go a stuck lookup that two calls shared still holds later calls until it returns; the pool does not." It sets no cap on the threads.

Measured on 0.1.2: 12 calls, one after another, each with a 50 ms deadline, against a resolver that hangs, left 12 resolver threads, one per call. All 12 ended when the resolver returned. The count grows only when every call waiting on a resolution gives up before the next call arrives, so a host with steady traffic shares one resolution. A host whose calls have short deadlines, behind a resolver that hangs, starts a thread for each such call until the resolver's own limits end them. glibc's defaults are a timeout of 5 seconds for a query and 2 attempts (`resolv.conf(5)`). When the process can start no more threads, the client already answers `unavailable`, and by then nothing else in the process can start a thread either.

### What other systems do

Read at the versions named; the files are under References.

- **gRPC** bounds a received message at 4 MiB by default, on the client too, and fails the call with `RESOURCE_EXHAUSTED` (grpc-go 1.66.0, `defaultClientMaxReceiveMessageSize = 1024 * 1024 * 4`; "grpc: received message larger than max (%d vs. %d)").
- **Connect** offers `WithReadMaxBytes`, which "limits the performance impact of pathologically large messages sent by the other party". Zero allows any size, and that is the default. Over the limit it answers `resource_exhausted`, after reading the rest of the message so that the connection can be used again (connect-go 1.17.0).
- **Twirp**'s generated Go client reads the whole body with `io.ReadAll` and sets no bound (twirp 8.1.3).
- **Dapr** bounds a body at `4Mi` by default (`--max-body-size`).
- **Django** bounds a request body at `DATA_UPLOAD_MAX_MEMORY_SIZE`, 2621440 bytes, and `None` turns the check off. It is a server's limit; Django has no client.
- **Lookups on threads.** asyncio runs `getaddrinfo` on its default executor, which has `min(32, cpus + 4)` threads; a lookup beyond that waits in the executor's queue. Node's `dns.lookup` runs on libuv's pool, 4 threads by default, and a lookup beyond that waits. Go's cgo resolver permits at most 500 threads, and a lookup at the limit waits for a slot or for its context to end. None of the three fails a lookup because the limit is reached.

## Options

For the body:

1. **Change nothing, and document it.** No host that works today changes. The 10 GiB case stays, and the guide would have to tell a deployer that one provider can exhaust a caller's memory.
2. **A bound that is off unless the deployer sets it.** No call that succeeds today fails. A host is protected only once its deployer has read about the key.
3. **A bound with a finite default, on the HTTP transport alone, with the kind a body the caller cannot read already gets.** Protects every host from its first call. A call whose reply over HTTP is above the default fails after an upgrade until the deployer raises the limit.
4. **The same bound, failing with `unavailable` whatever the status.** One kind. An idempotent call would move to the next provider (0031 Decision 4), which runs the action again and sends the same reply.
5. **The same bound, with a new standard kind, `resource_exhausted`.** The name gRPC and Connect use, and one spec 01 reserves (CON-23). It changes spec 01's table, spec 03's statuses and the projection of every action, and so the reference document.
6. **One bound for both transports**, on the reply's JSON text. One outcome in every mode. It refuses in-process calls that succeed today, to guard memory the process has already spent.

For the resolutions:

7. **Leave them as they are.**
8. **A cap per origin; at the cap a call fails at once with `unavailable`.**
9. **A cap per origin; at the cap a call waits on the newest resolution running.**
10. **One resolution per origin, never forgotten**, as Go holds later calls on a lookup that others joined.
11. **One pool of resolver threads for the process**, as asyncio and libuv have.

## Decision

Options 3 and 9.

### 1. The client bounds the body of every response, at 4194304 bytes unless the host's settings say otherwise

The HTTP client reads the body of a final response only up to a limit of the caller's host, in bytes. The limit applies to a reply and to an error body alike.

What counts is every byte of the response after its header section. For a body with a declared length that is the length. For a chunked body it is the chunk-size lines, the chunks' data and the line ends after them, and the trailer section. For a body that runs to the end of the connection it is the bytes received. So no framing lets a provider send more than the limit: without the size lines, a chunked body of one-byte chunks could carry 65536 bytes of size line for each byte of data.

A body of exactly the limit, with a declared length, is read. A chunked body is refused a little below the limit, by the size of its framing.

The limit is `NEOLITH["REMOTE_REPLY_MAX_SIZE"]`: one number for the host (Decision 6). Absent, it is 4194304, which is 4 MiB. `None` means no limit, which is what 0.1 does.

Why 4 MiB. By the ratios measured above, a body at the limit costs the client about 12 MiB for the call in flight, where 64 MiB cost 193. It is gRPC's default for a received message and Dapr's for a body. It is above Django's default for a request body, so a request that a provider's host admitted under that default can come back as a reply of the same size.

Alternatives weighed:

- **Off unless set (option 2).** It is the smallest change, and Connect and Twirp ship that way. K9 asks for secure by default, and the measured case is one a deployer meets only when a provider misbehaves, which is too late to learn of a key. Before 1.0 a breaking change is allowed when it is not silent (G6), and this one is announced three ways: the release's changelog entry, the caller's log line that names the key (Decision 3), and the guide.
- **2621440, Django's number for a request.** One number for both directions. Replies are more often lists than requests are, and the smaller default fails more calls for no gain against the case measured.
- **Read Django's `DATA_UPLOAD_MAX_MEMORY_SIZE` for replies too**, as the provider's side reads it for requests. No new key (principles 10 and 12). That setting bounds what the public may post to the host; a reply comes from a provider the deployer configured. A deployer who raises one would not expect to raise the other.
- **A constant with no key**, as every other limit of the client is (0028). A host whose contract returns a large reply would have no way to keep working over HTTP.
- **An option of each provider's entry.** A limit per provider. 0014 keys entries by contract identity, so a limit for one host would be written once per identity, and its `OPTIONS` would no longer be exactly `url`. One number for the host is the smaller form, and a later option can narrow it (open question 1).
- **Count the chunks' data only.** A chunked body of exactly the limit would then be read, as one with a declared length is. The size lines would stay unbounded, each up to 65536 bytes, which is the harm in another place.

### 2. A response over the limit is refused before its body is read, and its connection is closed

The client judges the framing first, as 0028's response table has it. A response outside that table fails as it does today, whatever its length says. A `204` or a `304` has no body, so the limit does not apply to it. For every other final response:

- one that declares a `Content-Length` above the limit is refused once its header section is read. The client asks the socket for none of the body;
- a chunked body is refused at the chunk-size line whose chunk would take the count above the limit, before that chunk's data is read, or as soon as its size lines and trailer take the count above it;
- a body that runs to the end of the connection is refused at the first receive that takes the count above the limit.

The connection is then closed, never pooled. The client holds at most the limit and one receive, 65536 bytes, of any body. A deadline that passes first still ends the call with `timeout` (TRN-38, TRN-64).

This narrows 0028's response table. Its framing row says: "The body is read in full; one that ends early, by a reset, a ragged TLS end or a close before its length, is outside the table." **The narrowing.** That sentence now reads: "The body is read in full when it is within the limit of the caller's host (0039 Decisions 1 and 2); one that ends early, by a reset, a ragged TLS end or a close before its length, is outside the table." The sentence under the table, "The client hands the transport the final status and the body's bytes.", now reads: "The client hands the transport the final status and the body's bytes, or the final status alone when the body is above the limit of the caller's host (0039 Decision 2)."

Alternative weighed: **read and discard the rest, to keep the connection**, as connect-go does. A pooled connection is worth one handshake. Discarding costs the time and the network of the whole body, which for the 10 GiB case is most of the harm.

### 3. A success response over the limit is `internal`, and any other is `unavailable`

A response refused under Decision 2 is mapped by its status, as spec 03 maps a body the caller cannot read:

- **A success status (2xx):** the call fails with `internal`. The provider answered and its reply could not be read, which is what spec 01 says `internal` means, and HTTP-19 gives the same kind to a success response whose body is not a valid reply. The caller's message is the fixed text with the trace identifier (CON-46). The caller's host logs the cause once under that identifier: the provider's origin, the status, the limit, the key's name, and the declared length when the response declared one.
- **Any other status:** the body is not read, so the response carries no neolith error body, and the call fails with `unavailable` (HTTP-19), with the message `the provider at <origin> answered <status> with a body above this host's limit of <limit> bytes`. The transport logs it once at `WARNING`, as it logs a non-success status without a neolith error body today, with the same cause.

No message to the caller carries the declared length, since 0028 lets no message carry a header value. The log line may: it is 1 to 18 digits.

So an idempotent call whose reply is over the limit does not move to the next provider. One answered by an oversized error response does, as it does for any non-success response without a neolith error body (0031 Decision 4). That includes an oversized error a neolith provider's host sent. Spec 02 says a call is not moved by "an error a provider's host delivered of another kind", and that sentence speaks of an error the caller read: a caller that does not read a body cannot tell a neolith error from a proxy's page. A body nested deeper than the caller's reader admits is treated the same way today.

`internal` is not retry safe, which is right here: a second try gets the same reply.

This narrows two records.

- **0033 Decision 6.** Its sentences "The client reads a reply, and an error body, in full (0028 open question 1). It sets no bound in 0.1." now read: "The client reads a reply, and an error body, in full when it is within the limit of the caller's host (0039 Decisions 1 and 2). It set no bound in 0.1." Its sentence "A bound needs a kind: spec 01 has none for "too large", and `internal` or `unavailable` would each say something else." now reads: "A bound needs no kind of its own: a body the caller refuses for its limit is a body the caller does not read, which is `internal` for a success response and `unavailable` for any other (0039 Decision 3)."
- **0008 Decision 2.** Its sentence "A reply or an error that arrives but does not validate against the contract surfaces as `internal`, apart from an error of a kind the caller does not know (Decision 5)." now reads: "A reply or an error that arrives but does not validate against the contract, and a reply that the caller's host refuses to read for its limit on a response's body (0039 Decision 3), surfaces as `internal`, apart from an error of a kind the caller does not know (Decision 5)." The sentence before it, "A transport failure surfaces only as one of those two.", stands: the transport carried the call, and the provider answered it.

Alternatives weighed:

- **`unavailable` whatever the status (option 4).** A large reply is the ordinary case of this limit, a contract that returns much data. `unavailable` would send every such idempotent call to each provider in turn, for a reply none of them can deliver, and spec 01 gives that kind to a provider that could not be reached. An oversized error body is the rare case, and there the caller has no kind to read.
- **`resource_exhausted` (option 5).** A caller could branch on it. No caller can do anything with it that it cannot do with `internal`: the fix is a setting or a smaller reply, and the log names both. A standard kind is a change to three specification documents and the reference document, for an outcome one transport produces. It stays reserved (open question 2).
- **`internal` whatever the status.** One kind for "too large", and an oversized neolith error would not move a call. A proxy's oversized error page would then stop an idempotent call from moving, where the same page a little smaller moves it.

### 4. The in-process transport sets no limit, and the refusal joins the specification's list of refusals on one transport

The in-process transport hands on a reply of any size, as it does today. The refusal of Decision 2 is placed on the HTTP transport alone, and spec 06 lists it beside the four it has (Decision 7).

This is the choice 0033 Decision 6 declined to make for 0.1, and this record makes it with the measurement that record asked for. The reasons are those 0033 Decision 1 gave for a request: in-process, the reply is already in the memory of the process that would refuse it, so a limit guards nothing there, and it would fail calls that succeed today. The request's limit and the reply's limit are then the same kind of thing, each set by the host that receives, each over HTTP only.

It narrows one sentence of 0033 Decision 1: "The other outcomes the specification places on the HTTP transport alone are `unauthenticated`: a call from an app that holds no signing key, which the caller refuses (spec 03, HTTP-18), and a call from an app the provider's host holds no key for (0027)." **The narrowing.** That sentence is followed, from this record on, by: "Since 0039 there is a fifth, which is neither kind: a response the caller refuses for its limit on the body (0039 Decisions 3 and 4)."

The cost is principle 5's: a call that succeeds attached can fail detached, when its reply is above the limit. The same has been true of its request since 0.1, at a smaller number.

Alternative weighed: **one bound for both transports (option 6).** The connector could refuse a reply's JSON text above the limit in every mode, and CNF-1 would need no exception. It turns a limit on what a network may deliver into a limit on what a contract may return, which is a rule for spec 01 and for contract authors, not for a transport (open question 3).

### 5. At most four resolutions of one origin's name run at a time, and a call at the cap waits on the newest

A pool counts the resolutions of its origin's name that are still running, forgotten ones included. A call that needs a resolution:

1. joins the one that calls are waiting on, when there is one, as today;
2. otherwise starts a new one, when fewer than four are running;
3. otherwise waits on the newest one running, and calls that come while it waits join it there.

In each case the call waits for its own limit. It uses the result of the resolution it waited on, a list of addresses or a failure, as calls that share one do today. At its limit it gets what 0028 gives: `timeout`, unsent, at its deadline; `unavailable` at the connect cap or at its share of the connect phase (0031 Decision 5). No kind and no message is new.

Four is a constant of the transport, like the others of 0028. The count starts at zero in a forked child, and in any other process than the one that built the pool, since neither has the parent's threads.

So a resolver that hangs holds at most four threads for each origin, where it held one for each call that gave up.

The cost is a fresh resolution. In 0.1 a call that finds every earlier resolution abandoned starts its own, and that one succeeds when the resolver has recovered. At the cap the call waits on a stuck one, and fails at its own limit where 0.1 would have served it. That lasts until one of the four ends, which the resolver's own limits decide: with glibc's defaults, a query times out after 5 seconds and is tried twice.

This narrows 0028 Decision 2. **The narrowing.** Its sentence "When every call waiting on a resolution stops waiting before it ends, the pool forgets it: the next call starts its own, and the forgotten thread runs to its end with its result unused." now reads: "When every call waiting on a resolution stops waiting before it ends, the pool forgets it: the next call starts its own while fewer than four resolutions of that origin's name are still running, and waits on the newest of them otherwise (0039 Decision 5). A forgotten thread runs to its end." The sentence after it ends "the pool does not.", and now ends: "the pool does not, until four resolutions of that origin's name are running (0039 Decision 5)."

Why four. One would be Go's rule, which 0028 weighed and declined: a single resolution that stalls, as one does for glibc's 5 seconds when a query gets no answer, would hold every later call to that origin. Four lets three more start beside it. A larger number buys little. Calls with short deadlines fill any cap quickly, as four calls of 50 ms fill this one in 200 ms, so the number sets how many threads a hang may hold, not how soon a recovery is found. libuv's pool, which Node resolves names on, has four threads by default.

Alternatives weighed:

- **Fail at once with `unavailable` at the cap (option 8).** This was the first form considered, and reading the alternatives turned it over. It frees the caller's thread at once, and an idempotent call under `local-first` moves without waiting. It has the cost above and adds to it: a call at the cap fails even when one of the four would have answered within its deadline, as it would when they are slow, not stuck. It is a new outcome with a message of its own, where waiting adds none. None of the systems read above fails a lookup at its limit; each waits.
- **Leave it (option 7).** No call loses a fresh resolution. The count is bounded only by the resolver's own time limits, by nothing neolith controls, and the process's thread limit is shared with the server.
- **One per origin, never forgotten (option 10).** At most one thread per origin. Every call waits on a resolution that may be the one that stalled, which is the case 0028 chose against.
- **A pool for the process (option 11).** One number for the host. One origin whose name hangs would hold every thread, and calls to other origins would wait behind it. Node's documentation notes the "surprising negative performance implications" of `dns.lookup` on a shared pool.
- **A key for the cap.** No deployment has shown a need to tune it, and the other constants of the client have none.

### 6. The admitted set

This record adds one key to 0022's table of `NEOLITH` keys, with one form. 0022 is not edited: "each later record that adds a key adds a row with its one form".

| Input | Admitted | Refused, with its message |
|---|---|---|
| `NEOLITH["REMOTE_REPLY_MAX_SIZE"]` | Absent (4194304), `None` (no limit), or a number of bytes: an `int`, not a `bool`, from 1 to 999999999999999999. | `NEOLITH["REMOTE_REPLY_MAX_SIZE"]: expected a number of bytes as an int, or None, got <type>`; `NEOLITH["REMOTE_REPLY_MAX_SIZE"]: is outside 1 to 999999999999999999 bytes`. |

- The upper end is the longest length the client's reader admits, 18 digits (0028). A larger number would be a second way to write "no limit", which `None` already says.
- Neither message shows the value. 0033 Decision 7 would allow it for a number; a refused `int` can be longer than Python converts to text.
- The key is admitted in a host with no remote provider, where it has no effect, so that hosts built from one settings base can share it.
- The key may change under `override_settings`, as `REQUEST_DEADLINE` may (0022 Decision 3): it is a number read when a response is read, and nothing is built from it at set-up.
- It adds no system check, no public Python name and no command-line option.

Alternative weighed: **the name `REMOTE_RESPONSE_MAX_SIZE`.** It is exact, since the limit covers an error body too. *Reply* is the word the specification and the guide use for what a call returns, and it is what a deployer who meets the limit will look for. The key's documentation says that it bounds an error body as well.

### 7. What the specification says

One requirement is added, in spec 03 under *Sending a call and reading its response*, after HTTP-6. It mirrors HTTP-40:

> **HTTP-new-r1.** A caller MAY refuse a response whose body is above a limit of its own. It refuses before it reads the body when the response states the body's length. It then fails the call with `internal` when the status is a success, and otherwise as a response that carries no neolith error body (HTTP-19), and closes the connection.

Two sentences of prose change, neither with an ID:

- Spec 02, under *The transport interface*, says a transport produces "`internal` for a reply or error from the provider that does not validate against the contract". It becomes: "`internal` for a reply or error from the provider that does not validate against the contract, or for a reply the caller refuses to read (03, HTTP-new-r1)", with 03 linked as spec 02 links it.
- Spec 06's paragraph after CNF-1 lists four refusals placed on one transport. It begins "In 0.1 there are four, all on the HTTP transport", cites ADR 0033 Decision 1, and ends with "and a request over plain HTTP to a host that requires HTTPS", citing ADR 0011. It becomes "In 0.1 there are five, all on the HTTP transport", cites ADR 0039 Decision 4 beside ADR 0033, keeps its four items as they are, and ends with a fifth: "and a response that a caller refuses for a limit of its own on the body (HTTP-new-r1), which no in-process call meets."

Nothing is withdrawn, and no requirement changes its words. The requirement joins draft 0.1 of the specification, the version it is at; this record does not change that version.

Decision 5 adds no requirement. TRN-64 already says a caller stops waiting at its deadline while it resolves the provider's name, and the cap adds no kind and no message.

No case is added to the neutral case files. HTTP-new-r1 is a MAY, so it binds no implementation, as HTTP-40 has no case. django-neolith's own tests cite it (Decision 8).

### 8. Tests

**The client**, over a socket pair as 0028 Decision 9 has it, with the limit given to the client:

- a body of exactly the limit with a declared length is read, and one a byte longer is refused with no body byte sent by the stand-in, the call ending before a deadline that is far away;
- a chunked body is refused at the chunk that would pass the limit, with that chunk's data never sent; one of one-byte chunks is refused by its size lines; one is refused by its trailer section;
- a body to the end of the connection is refused at the receive that passes the limit;
- in each refusal the client's buffer never holds more than the limit and one receive, the connection is closed, and the next call opens a new one;
- a `204` and a `304` with a `Content-Length` above the limit are read as they are today;
- a response with two `Content-Length` fields, one above the limit, is outside the table, as today;
- a deadline that passes before the limit is reached is `timeout`;
- with no limit, a body above the default is read.

**The transport.** Each of these cites HTTP-new-r1:

- a 200 over the limit is `internal`, with the trace identifier in the message, and one log line that names the origin, the status, the limit, the key and the declared length;
- a 503 over the limit is `unavailable`, with Decision 3's message and one `WARNING`;
- no message to the caller carries the declared length;
- under `local-first`, the first does not move an idempotent call and the second does.

**The in-process transport** (Decision 4): with the limit set below a reply's size, the call returns the reply.

**The settings row**, through 0022's plain function:

- one refused value per message of Decision 6: `True`, `1.5`, `"4194304"`, `0`, `-1`, `10**18`, and an `int` of 5000 digits, whose refusal raises nothing else;
- the key absent, `None` and a number, each read back; the key in a host with no remote provider, admitted;
- the key changed under `override_settings`, and a call made inside the override held to the new limit.

**The resolutions**, with 0028's resolver stand-in held by an event, so nothing sleeps (T3):

- 12 calls one after another with a short deadline leave four resolver threads, and each call ends with `timeout`, unsent;
- a call with a connect bound and no deadline ends with `unavailable` at the bound;
- when the stand-in is released with addresses, a call waiting on the newest resolution connects, and the count returns to zero; released with a failure, that call ends with `unavailable`, its name not resolved;
- two origins each get four;
- a forked child, and a pool used in another process, start at zero.

**Parity.** No `over_both` case changes: the reference provider sends no reply near the limit.

## What a host that works on 0.1.2 sees after upgrading

- A call over HTTP whose response body is above 4194304 bytes fails, where it succeeded: with `internal` for a reply, and `unavailable` for an error response. The caller's log names `NEOLITH["REMOTE_REPLY_MAX_SIZE"]`. Setting the key to a larger number, or to `None`, restores 0.1's behaviour. This is a breaking change, and the pull request that builds it is marked so (G6).
- In-process calls do not change.
- Behind a resolver that hangs, a caller's host holds at most four resolver threads per origin. While four are stuck, a call to that origin waits on one of them and cannot start a fresh resolution.
- Nothing changes on the wire, and no provider needs a change.

## Consequences

- A caller's host is protected from a response of any size from its first call, at the cost of one more outcome that only the HTTP transport has, listed in spec 06.
- A deployer whose contract returns more than 4 MiB over HTTP sets one key. The guide says so beside `REMOTE_PROVIDERS`, with the two outcomes and the log line.
- `NEOLITH` gains its ninth key. 0028's sentence that it "adds no key to `NEOLITH`" stays true of that record.
- An oversized error body from a neolith provider, such as a declared kind whose detail holds a large text, reaches the caller as `unavailable`, not as its kind, and moves an idempotent call under `local-first`.
- The limit bounds the bytes the client holds, not the memory that reading them takes, which today is about three times the body for a declared length. Reading with fewer copies needs no record and is left to an issue of its own.
- After four resolutions of one name are stuck, a recovered resolver is not used for that origin until one of them ends.
- 0028 open question 1 is settled. It is in that record, not in `docs/open-questions.md`, so no item is removed there.

Follows principles 6 (*visible failure over transparent calls*) and 12 (*small core over broad features*), and K9. It departs from principle 5 (*same semantics over same mechanics*) in the one place Decision 4 states.

## The build plan

Two pull requests into `release/0.2.0`, in this order. Both edit `src/neolith/_http.py`, so the second starts when the first has merged.

1. **`feat!: refuse a response body above the caller's limit`.** Decisions 1 to 4, 6 and 7, with HTTP-new-r1, numbered there. Files:
   - `src/neolith/_http.py` (the reader and `exchange`) and `src/neolith/_http_transport.py` (the mapping and the messages);
   - `src/neolith/_checks.py` and `src/neolith/_host.py` (the key, its row and its view);
   - `spec/03-http-transport.md`, `spec/02-transports.md` and `spec/06-conformance.md` (Decision 7);
   - `docs/django-host.md`;
   - `tests/test_http_client.py`, `tests/test_http_transport.py`, `tests/test_connector.py` and `tests/test_host_settings.py` (Decision 8, all but the resolutions);
   - this record and `docs/adr/README.md`, marked Accepted; 0008, 0028 and 0033, each with its `Narrowed by 0039` line, Decision 5 included.

   It closes #251. Its description has a *Breaking changes* section.
2. **`fix: run at most four resolutions of one origin's name`.** Decision 5. Files: `src/neolith/_http.py` (`Pool`), `tests/test_http_client.py`, and `docs/django-host.md` (one sentence under *What a call costs*). It touches no requirement.

Between the two merges this record is Accepted and Decision 5 is not yet built. No requirement depends on it, so the code and the specification agree throughout (P1).

## Open questions

1. **A limit per provider.** An option of an entry that narrows the host's limit for one provider, when a deployment needs two limits. 0014's open question 1 expects the group form to be weighed again when a second per-host option arrives.
2. **A kind for "too large".** `resource_exhausted` stays reserved (CON-23). A record that adds it would also say whether a provider's host uses it for HTTP-40, which is `invalid_argument` today.
3. **A limit on what a contract may return**, in every mode, as a rule of spec 01 (Decision 4's alternative). No measurement asks for it.

## References

- #251, the measurements.
- grpc-go 1.66.0: `clientconn.go` (`defaultClientMaxReceiveMessageSize`), `rpc_util.go` (the `ResourceExhausted` errors). gRPC core 1.66.0: `include/grpc/impl/grpc_types.h` (`GRPC_DEFAULT_MAX_RECV_MESSAGE_LENGTH`), `src/core/ext/filters/message_size/message_size_filter.cc`.
- connect-go 1.17.0: [`option.go`](https://github.com/connectrpc/connect-go/blob/v1.17.0/option.go) (`WithReadMaxBytes`), `protocol_connect.go` (`CodeResourceExhausted`, and the read to the end "to allow connection re-use").
- twirp 8.1.3: `protoc-gen-twirp/generator.go` (the generated client's `io.ReadAll`).
- Dapr: [arguments and annotations](https://docs.dapr.io/reference/arguments-annotations-overview/) (`--max-body-size`).
- Django 6.1: `conf/global_settings.py` (`DATA_UPLOAD_MAX_MEMORY_SIZE`), `http/request.py`.
- Python 3.13: `asyncio/base_events.py` (`getaddrinfo`), `concurrent/futures/thread.py` (`max_workers`).
- libuv 1.48.0: [`docs/src/threadpool.rst`](https://github.com/libuv/libuv/blob/v1.48.0/docs/src/threadpool.rst). Node.js 22.11.0: [`doc/api/dns.md`](https://github.com/nodejs/node/blob/v22.11.0/doc/api/dns.md), implementation considerations.
- Go 1.23.0: `src/net/rlimit_unix.go` (`concurrentThreadsLimit`), `src/net/net.go` (`acquireThread`), `src/net/lookup.go` (`lookupGroup`).
- `resolv.conf(5)`: [`timeout` and `attempts`](https://man7.org/linux/man-pages/man5/resolv.conf.5.html).
