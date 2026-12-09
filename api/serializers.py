"""Request validation for the API."""

from rest_framework import serializers


class StrictPesewasField(serializers.Field):
    """A positive whole number of pesewas, sent as a JSON integer.

    DRF's IntegerField is too forgiving for money: it accepts "3000" (text) and
    3000.0 (a float). Here only a real JSON integer is accepted, and never
    true/false (Python treats True as the integer 1).
    """

    default_error_messages = {
        "type": "Must be a JSON integer number of pesewas (e.g. 3000 for GHS 30.00).",
        "positive": "Must be greater than zero.",
    }

    def to_internal_value(self, data):
        if not isinstance(data, int) or isinstance(data, bool):
            self.fail("type")
        if data <= 0:
            self.fail("positive")
        return data

    def to_representation(self, value):
        return value


class PayoutDestinationSerializer(serializers.Serializer):
    provider = serializers.CharField(max_length=50)
    account_number = serializers.RegexField(r"^[0-9]{6,20}$", max_length=20)


class TransferRequestSerializer(serializers.Serializer):
    """Either `destination` (one of our accounts) or `payout` (a customer of another provider)."""

    source = serializers.CharField(max_length=64)
    destination = serializers.CharField(max_length=64, required=False)
    payout = PayoutDestinationSerializer(required=False)
    amount = StrictPesewasField()
    currency = serializers.RegexField(r"^[A-Z]{3}$", max_length=3)
    description = serializers.CharField(max_length=200, required=False, default="")

    def validate(self, attrs):
        if ("destination" in attrs) == ("payout" in attrs):
            raise serializers.ValidationError(
                {"destination": "Send exactly one of `destination` or `payout`."}
            )
        if attrs["source"] == attrs.get("destination"):
            raise serializers.ValidationError({"destination": "Must be different from source."})
        return attrs


class WebhookEndpointRequestSerializer(serializers.Serializer):
    url = serializers.URLField(max_length=500)

    def validate_url(self, value):
        from webhooks.urls_guard import UnsafeWebhookUrl, check_webhook_url

        try:
            check_webhook_url(value)
        except UnsafeWebhookUrl as error:
            raise serializers.ValidationError(str(error)) from error
        return value
