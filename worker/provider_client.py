from typing import Optional

import requests


class ProviderError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None, code: Optional[str] = None,
                 retry_after: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        # Seconds to wait, or None if the header is missing or not a whole number.
        self.retry_after = int(retry_after) if retry_after and retry_after.isdecimal() else None

    @property
    def is_decline(self) -> bool:
        return self.status_code == 402

    @property
    def is_temporary(self) -> bool:
        """True for 429 and 5xx, where the same request may work later."""
        return self.status_code is not None and (self.status_code == 429 or self.status_code >= 500)


class ProviderClient:
    """Thin client for the Kestrel Payments API (see PROVIDER_API.md)."""

    def __init__(self, base_url: str, api_key: str, timeout: float = 2.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "billing-worker/0.3",
        })

    def create_charge(self, customer_id: str, amount: int, currency: str,
                      description: Optional[str] = None, metadata: Optional[dict] = None,
                      idempotency_key: Optional[str] = None) -> dict:
        payload = {"customer": customer_id, "amount": amount, "currency": currency}
        if description:
            payload["description"] = description
        if metadata:
            payload["metadata"] = metadata
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        charge = self._request("POST", "/v1/charges", json=payload, headers=headers)
        if not isinstance(charge, dict) or "id" not in charge:
            raise ProviderError("provider returned a success response without a charge")
        return charge

    def get_charge(self, charge_id: str) -> dict:
        return self._request("GET", f"/v1/charges/{charge_id}")

    def list_charges(self, limit: int = 100, starting_after: Optional[str] = None,
                     customer: Optional[str] = None) -> dict:
        params = {"limit": limit}
        if starting_after:
            params["starting_after"] = starting_after
        if customer:
            params["customer"] = customer
        return self._request("GET", "/v1/charges", params=params)

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            resp = self.session.request(method, self.base_url + path, timeout=self.timeout, **kwargs)
        except requests.RequestException as e:
            raise ProviderError(f"request to provider failed: {e}") from e

        if resp.status_code >= 400:
            try:
                err = resp.json()["error"]
                message, code = err.get("message"), err.get("code") or err.get("type")
            except (ValueError, KeyError, TypeError, AttributeError):
                message = code = None  # not the documented error body
            raise ProviderError(
                message or f"provider returned HTTP {resp.status_code}",
                status_code=resp.status_code,
                code=code,
                retry_after=resp.headers.get("Retry-After"),
            )
        try:
            return resp.json()
        except ValueError as e:
            raise ProviderError("provider returned an unreadable response",
                                status_code=resp.status_code) from e
