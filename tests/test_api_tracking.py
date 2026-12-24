"""Test API call tracking functionality"""

import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, ".")

import api_client
import gh_client
import sync


class TestAPITracking(unittest.TestCase):
    """Tests for API call tracking and statistics"""

    def setUp(self):
        """Save original counter values before each test."""

        self.original_control_d_calls = api_client._api_stats["control_d_api_calls"]
        self.original_blocklist_fetches = api_client._api_stats["blocklist_fetches"]

    def tearDown(self):
        """Restore original counter values after each test."""

        api_client._api_stats["control_d_api_calls"] = self.original_control_d_calls
        api_client._api_stats["blocklist_fetches"] = self.original_blocklist_fetches

    def test_api_stats_initialized(self):
        """Test that _api_stats is properly initialized"""

        # Should have both counters
        self.assertIn("control_d_api_calls", api_client._api_stats)
        self.assertIn("blocklist_fetches", api_client._api_stats)
        # Should start at 0
        self.assertIsInstance(api_client._api_stats["control_d_api_calls"], int)
        self.assertIsInstance(api_client._api_stats["blocklist_fetches"], int)

    @patch("httpx.Client")
    def test_verify_access_increments_counter(self, mock_client_class):
        """verify_access_and_get_folders uses _api_get and counts the access check."""

        initial_count = api_client._api_stats["control_d_api_calls"]
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "body": {"groups": [{"group": "Folder A", "PK": "id_a"}]}
        }
        mock_response.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_response

        result = sync.verify_access_and_get_folders(mock_client, "profile123")

        self.assertEqual(result, {"Folder A": "id_a"})
        self.assertEqual(
            api_client._api_stats["control_d_api_calls"], initial_count + 1
        )

    @patch("httpx.Client")
    def test_api_get_increments_counter(self, mock_client_class):
        """Test that _api_get increments the API call counter"""

        # Record initial value
        initial_count = api_client._api_stats["control_d_api_calls"]

        # Mock the client and response
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_response

        # Call _api_get
        api_client._api_get(
            mock_client, "https://api.controld.com/profiles/test/groups"
        )

        # Verify counter was incremented by 1
        self.assertEqual(
            api_client._api_stats["control_d_api_calls"], initial_count + 1
        )

    @patch("httpx.Client")
    def test_api_post_increments_counter(self, mock_client_class):
        """Test that _api_post increments the API call counter"""

        # Record initial value
        initial_count = api_client._api_stats["control_d_api_calls"]

        # Mock the client and response
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_client.post.return_value = mock_response

        # Call _api_post
        api_client._api_post(
            mock_client,
            "https://api.controld.com/profiles/test/groups",
            {"key": "value"},
        )

        # Verify counter was incremented by 1
        self.assertEqual(
            api_client._api_stats["control_d_api_calls"], initial_count + 1
        )

    @patch("httpx.Client")
    def test_api_delete_increments_counter(self, mock_client_class):
        """Test that _api_delete increments the API call counter"""

        # Record initial value
        initial_count = api_client._api_stats["control_d_api_calls"]

        # Mock the client and response
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_client.delete.return_value = mock_response

        # Call _api_delete
        api_client._api_delete(
            mock_client, "https://api.controld.com/profiles/test/groups/1"
        )

        # Verify counter was incremented by 1
        self.assertEqual(
            api_client._api_stats["control_d_api_calls"], initial_count + 1
        )

    @patch("httpx.Client")
    def test_api_post_form_increments_counter(self, mock_client_class):
        """Test that _api_post_form increments the API call counter."""

        # Record initial value
        initial_count = api_client._api_stats["control_d_api_calls"]

        # Mock the client and response
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_client.post.return_value = mock_response

        # Call _api_post_form
        api_client._api_post_form(
            mock_client,
            "https://api.controld.com/profiles/test/rules",
            {"key": "value"},
        )

        # Verify counter was incremented by 1
        self.assertEqual(
            api_client._api_stats["control_d_api_calls"], initial_count + 1
        )

    @patch("httpx.Client")
    def test_api_post_form_uses_form_content_type(self, mock_client_class):
        """Test that _api_post_form passes Content-Type: application/x-www-form-urlencoded.

        This is the distinguishing behavior vs _api_post, which does not set that header.
        """

        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_client.post.return_value = mock_response

        api_client._api_post_form(
            mock_client,
            "https://api.controld.com/profiles/test/rules",
            {"key": "value"},
        )

        # Verify the post was made with the correct Content-Type header
        mock_client.post.assert_called_once_with(
            "https://api.controld.com/profiles/test/rules",
            data={"key": "value"},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def test_gh_get_increments_blocklist_counter(self):
        """Test that _gh_get increments the blocklist fetch counter"""

        # Record initial value
        initial_count = api_client._api_stats["blocklist_fetches"]

        # Clear cache to ensure we make a fresh request
        gh_client._cache.clear()

        # Mock the streaming response
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"Content-Type": "application/json"}
        mock_response.iter_bytes.return_value = [b'{"test": "data"}']
        mock_response.__enter__ = MagicMock(return_value=mock_response)
        mock_response.__exit__ = MagicMock(return_value=False)

        with (
            patch("gh_client._gh") as mock_gh_client,
            patch("gh_client.validate_folder_url", return_value=True),
        ):
            mock_gh_client.stream.return_value = mock_response

            # Call _gh_get (validation is mocked; only the counter matters here)
            gh_client._gh_get("https://example.com/blocklist.json")

        # Verify blocklist counter was incremented by at least 1
        self.assertGreaterEqual(
            api_client._api_stats["blocklist_fetches"], initial_count + 1
        )


if __name__ == "__main__":
    unittest.main()
