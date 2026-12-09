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


class TransferRequestSerializer(serializers.Serializer):
    source = serializers.CharField(max_length=64)
    destination = serializers.CharField(max_length=64)
    amount = StrictPesewasField()
    currency = serializers.RegexField(r"^[A-Z]{3}$", max_length=3)
    description = serializers.CharField(max_length=200, required=False, default="")

    def validate(self, attrs):
        if attrs["source"] == attrs["destination"]:
            raise serializers.ValidationError({"destination": "Must be different from source."})
        return attrs
