from django.apps import AppConfig


class SubscriptionsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core.applications.subscriptions'

    def ready(self):
        # Count uploaded files against each plan's storage limit.
        from django.db.models.signals import post_delete
        from django.db.models.signals import post_save

        from core.applications.subscriptions import storage_tracking
        from core.applications.subscriptions.models import Plan
        from core.applications.subscriptions.models import PlanFeature
        from core.applications.subscriptions.services.entitlements import invalidate_plan_on_commit

        storage_tracking.connect()

        # Billing anomalies (wrong amount, paid after close) email a person.
        from core.applications.subscriptions.alerts import on_billing_anomaly
        from core.applications.subscriptions.signals import billing_anomaly

        billing_anomaly.connect(on_billing_anomaly, weak=False, dispatch_uid="billing:anomaly_alert")

        # Editing a plan (limits, features) in the admin applies to its organizations at once.
        def plan_changed(sender, instance, **kwargs):
            invalidate_plan_on_commit(instance.pk)

        def plan_feature_changed(sender, instance, **kwargs):
            invalidate_plan_on_commit(instance.plan_id)

        # Saving a subscription (e.g. moving an organization to another plan in the admin) applies at
        # once too; otherwise the cached limits stayed for up to BILLING_ENTITLEMENTS_TTL_SECONDS (5 min).
        from core.applications.subscriptions.models import Subscription
        from core.applications.subscriptions.services.entitlements import invalidate_on_commit

        def subscription_changed(sender, instance, **kwargs):
            invalidate_on_commit(instance.organization_id)

        post_save.connect(subscription_changed, sender=Subscription, weak=False, dispatch_uid="entitlements:sub_saved")
        post_save.connect(plan_changed, sender=Plan, weak=False, dispatch_uid="entitlements:plan_saved")
        post_save.connect(plan_feature_changed, sender=PlanFeature, weak=False, dispatch_uid="entitlements:pf_saved")
        post_delete.connect(plan_feature_changed, sender=PlanFeature, weak=False, dispatch_uid="entitlements:pf_deleted")
