from galaxy.model import InferenceUsage
from galaxy.util import now
from galaxy_test.base.decorators import requires_admin
from .framework import (
    selenium_test,
    SeleniumIntegrationTestCase,
)


class TestInferenceUsageSeleniumIntegration(SeleniumIntegrationTestCase):
    run_as_admin = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["ai_user_daily_token_budget"] = 1000
        config["inference_services"] = {"error_analysis": {"source": "e-infra", "daily_token_budget": 500}}

    @selenium_test
    @requires_admin
    def test_ai_usage_on_storage_dashboard_and_admin_page(self):
        email = self.admin_login()
        user = self.get_logged_in_user()
        assert user
        user_id = self._app.security.decode_id(user["id"])
        with self._app.model.new_session() as session:
            session.add(
                InferenceUsage(
                    user_id=user_id,
                    day=now().date(),
                    scope="agent:error_analysis",
                    model="llama",
                    source="e-infra",
                    requests=2,
                    input_tokens=200,
                    output_tokens=50,
                    estimated=0,
                )
            )
            session.commit()

        self.navigate_to_storage_dashboard()
        dashboard = self.components.storage_dashboard
        dashboard.ai_usage_heading.wait_for_visible()
        dashboard.ai_usage_daily_table.wait_for_visible()
        self.screenshot("storage_dashboard_ai_usage")

        self.admin_open()
        self.components.admin.index.inference_usage.wait_for_and_click()
        self.components.admin.inference_usage.row_for_email(email=email).wait_for_visible()
        self.screenshot("admin_inference_usage")
