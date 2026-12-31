from django.urls import path

from fieldapi import api

app_name = 'fieldapi'

urlpatterns = [
    path('pair/', api.pair, name='pair'),
    path('me/', api.me, name='me'),
    path('visits/', api.visits, name='visits'),
    path('captures/', api.captures, name='captures'),
    path('captures/<uuid:capture_id>/', api.capture_detail, name='capture_detail'),
    path('captures/<uuid:capture_id>/photo/', api.capture_photo, name='capture_photo'),
]
