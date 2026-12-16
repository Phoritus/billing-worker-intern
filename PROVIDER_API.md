# Kestrel Payments API Reference (v1)

> Copied from the Kestrel developer portal for offline reference. Last synced 2026-08-14.
> The local mock in `mock_provider/` implements the Charges endpoints only.

## Contents

1. [Introduction](#introduction)
2. [Authentication](#authentication)
3. [Making requests](#making-requests)
4. [Errors](#errors)
5. [Charges](#charges)
6. [Changelog](#changelog)

---

## Introduction

The Kestrel API is organized around REST. It uses predictable resource-oriented
URLs, accepts JSON-encoded request bodies, returns JSON-encoded responses, and
uses standard HTTP response codes, authentication, and verbs.

| Environment | Base URL                              |
|-------------|---------------------------------------|
| Live        | `https://api.kestrelpay.example/v1`   |
| Test        | `https://api.kestrelpay.example/v1` (use a test key) |
| Local mock  | `http://127.0.0.1:8099/v1`            |

All amounts are expressed as integers in the smallest currency unit (for
example, `2900` is $29.00 USD). Currencies are three-letter lowercase ISO 4217
codes.

## Authentication

Authenticate by including your secret API key in the `Authorization` header
as a bearer token:

```
Authorization: Bearer sk_test_4f9a2c71e0b84d3a
```

Test keys are prefixed with `sk_test_`, live keys with `sk_live_`. Requests
without a valid key return `401 Unauthorized`. Keep secret keys out of client
code and version control.

## Making requests

### Request format

`POST` requests must send a JSON body with `Content-Type: application/json`.
Unknown parameters are ignored. All requests must be made over HTTPS in live
mode.

### Metadata

Charges accept a `metadata` object of up to 20 string key/value pairs (keys up
to 40 characters, values up to 500). Kestrel does not use metadata itself; it
is returned on the object and shown in the dashboard, which makes it a
convenient place to store your own identifiers such as an order or invoice ID.

### Pagination

List endpoints return results newest first and accept `limit` (1–100, default
10) and `starting_after`, an object ID that acts as a cursor. The response
includes `has_more`; to fetch the next page, pass the ID of the last object in
`data` as `starting_after`.

```json
{
  "object": "list",
  "data": [ { "id": "ch_3a1f...", "object": "charge", "...": "..." } ],
  "has_more": true
}
```

### Idempotent requests

The API supports idempotency for safely retrying requests without
accidentally performing the same operation twice. To perform an idempotent
request, provide an additional `Idempotency-Key: <key>` header with the
request. When a request is made with a key that has already completed, Kestrel
returns the stored result of the original request, including its status code,
and sets `Idempotent-Replayed: true` on the response. Results are stored
whether the original request succeeded or failed with a `4xx`; requests that
were never processed (for example because of a `5xx` or `429`) do not store a
result and may be retried with the same key.

A key may be any string up to 255 characters; we recommend V4 UUIDs or another
value with enough entropy to avoid collisions, generated once per logical
operation. Reusing a key with different parameters returns an
`idempotency_error`. Keys are retained for at least 24 hours. All `POST`
requests accept idempotency keys; `GET` requests are idempotent by definition.

Network failures can occur between your server and Kestrel, and a request that
times out on your side may still have completed on ours. Sending the same
idempotency key on retry is the recommended way to handle this.

### Versioning

The API version is fixed per account and can be upgraded from the dashboard.
Backwards-compatible changes (new endpoints, new optional parameters, new
response properties, new error `code` values) can be released at any time;
clients should tolerate unknown fields.

### Timeouts

Kestrel processes most charges in under 800 ms. p99 latency is typically under
3 s, but during card-network incidents responses can take substantially longer.
We recommend a client timeout of no less than 2 s.

## Errors

Kestrel uses conventional HTTP status codes. Codes in the `2xx` range indicate
success, `4xx` indicate a problem with the request as sent (a missing
parameter, a declined card), and `5xx` indicate an error on Kestrel's side.

| Status | Meaning |
|--------|---------|
| 200 OK | Everything worked as expected. |
| 400 Bad Request | The request was unacceptable, often due to a missing or invalid parameter. |
| 401 Unauthorized | No valid API key provided. |
| 402 Request Failed | The parameters were valid but the request failed (e.g. card declined). |
| 404 Not Found | The requested resource doesn't exist. |
| 409 Conflict | The request conflicts with another request in flight. |
| 429 Too Many Requests | Too many requests hit the API too quickly. |
| 500, 502, 503, 504 | Something went wrong on Kestrel's end. |

Error responses have a consistent body:

```json
{
  "error": {
    "type": "card_error",
    "code": "card_declined",
    "message": "Your card was declined."
  }
}
```

| `type` | Description |
|--------|-------------|
| `api_error` | Covers any other type of problem (e.g. a temporary problem with Kestrel's servers). Rare. |
| `authentication_error` | Invalid or missing API key. |
| `card_error` | The card can't be charged. The most common type of error. |
| `idempotency_error` | An idempotency key was reused with different parameters. |
| `invalid_request_error` | Invalid parameters. |
| `rate_limit_error` | Too many requests. See [Rate limits](#rate-limits). |

### Card errors

A `card_error` reflects a decision by the card issuer and will not change if
the same request is repeated. Common codes: `card_declined`,
`insufficient_funds`, `expired_card`, `incorrect_cvc`. Prompt the customer to
update their payment method.

### Rate limits

Kestrel applies rate limits per account and, for charges, per customer, to
protect cardholders from repeated authorization attempts. Default account
limits are 100 read and 100 write requests per second in live mode and 25 in
test mode; contact support to request a higher limit.

When a limit is exceeded the API responds with `429 Too Many Requests` and a
`rate_limit_error`. The response includes a `Retry-After` header giving the
number of seconds to wait before making a follow-up request. Requests sent
before that interval has elapsed will also be rejected. We recommend an
exponential backoff with jitter for `429` and `5xx` responses, using the
`Retry-After` value as a lower bound where present.

## Charges

A `Charge` represents an attempt to move money from a customer's stored payment
method into your Kestrel balance.

### The charge object

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Unique identifier, prefixed `ch_`. |
| `object` | string | Always `"charge"`. |
| `amount` | integer | Amount in the smallest currency unit. |
| `currency` | string | Three-letter ISO currency code, lowercase. |
| `customer` | string | ID of the customer that was charged. |
| `description` | string, nullable | Arbitrary string, shown on receipts. |
| `metadata` | object | Key/value pairs you attached. |
| `status` | string | `succeeded`, `pending`, or `failed`. |
| `created` | integer | Unix timestamp. |

### Create a charge

```
POST /v1/charges
```

Charges the customer's default payment method.

| Parameter | Required | Description |
|-----------|----------|-------------|
| `customer` | yes | ID of an existing customer. |
| `amount` | yes | Positive integer in the smallest currency unit. Minimum 50. |
| `currency` | yes | Three-letter ISO currency code. |
| `description` | no | Arbitrary string. |
| `metadata` | no | See [Metadata](#metadata). |

```bash
curl https://api.kestrelpay.example/v1/charges \
  -H "Authorization: Bearer sk_test_4f9a2c71e0b84d3a" \
  -H "Content-Type: application/json" \
  -d '{"customer": "cus_00042", "amount": 2900, "currency": "usd",
       "description": "Team plan - monthly"}'
```

Returns the charge object if the charge succeeded. Returns a `402` with a
`card_error` if the charge was declined.

```json
{
  "id": "ch_9f0c2a51d7e4b3",
  "object": "charge",
  "amount": 2900,
  "currency": "usd",
  "customer": "cus_00042",
  "description": "Team plan - monthly",
  "metadata": {},
  "status": "succeeded",
  "created": 1755170000
}
```

### Retrieve a charge

```
GET /v1/charges/:id
```

Returns the charge object, or `404` with `resource_missing`.

### List charges

```
GET /v1/charges
```

| Parameter | Description |
|-----------|-------------|
| `customer` | Only return charges for this customer. |
| `limit` | 1–100, default 10. |
| `starting_after` | Cursor for pagination. |

Returns a list object. See [Pagination](#pagination).

## Changelog

- **2026-06-02**: `Idempotent-Replayed` response header added.
- **2026-03-18**: Per-customer rate limiting on charge creation.
- **2025-11-04**: `metadata` limit raised from 10 to 20 keys.
- **2025-07-21**: `GET /v1/charges` supports `customer` filter.
