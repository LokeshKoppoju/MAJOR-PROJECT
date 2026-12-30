"""Server-side marker used to create a signed payment-review receipt.

This marker is not a payment result and does not represent customer consent.
The customer must still explicitly approve the signed receipt through the
confirmation endpoint before the Trusted Executor may contact the PMS/provider.
"""

PAYMENT_REVIEW_MARKER = "PAYMENT_REVIEW_REQUIRED"
