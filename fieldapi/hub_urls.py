from django.urls import path

from fieldapi import views_hub

app_name = 'field_hub'

urlpatterns = [
    path('devices/', views_hub.my_devices, name='devices'),
    path('devices/all/', views_hub.all_devices, name='all_devices'),
    path('devices/<uuid:device_id>/revoke/', views_hub.revoke_device, name='revoke'),
    path('loan/<int:loan_id>/review/', views_hub.review, name='review'),
]
