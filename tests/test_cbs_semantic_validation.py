"""Two small semantic sanity tests through the real configuration pipeline."""
import unittest

from post_optimization.preparation.configuration_preparation import (
    CBSResponseConversionError, prepare_cbs_configuration,
)
from test_cbs_configuration_pipeline import fixture


class TestCBSSemanticValidation(unittest.TestCase):
    def test_resource_consistency(self):
        request, result = fixture()
        self.assertEqual(len(prepare_cbs_configuration(request, result)), 2)
        for field, value, message in (
            ("node", "unknown-node", "nonexistent port"),
            ("port", "unknown-port", "nonexistent port"),
            ("streams", ["unknown-stream"], "Unknown stream"),
        ):
            with self.subTest(field=field):
                request, result = fixture()
                result["portClassGroups"][0][field] = value
                with self.assertRaisesRegex(CBSResponseConversionError, message):
                    prepare_cbs_configuration(request, result)

    def test_scope_consistency(self):
        request, result = fixture()
        request["optimizationTask"] = {"scope": {"trafficClasses": ["critical", "regular"]}}
        self.assertEqual(len(prepare_cbs_configuration(request, result)), 2)
        request["optimizationTask"]["scope"]["trafficClasses"] = ["critical"]
        with self.assertRaisesRegex(CBSResponseConversionError, "outside requested scope"):
            prepare_cbs_configuration(request, result)


if __name__ == "__main__":
    unittest.main()
