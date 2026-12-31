from django.urls import path

from frontlink import front_views

app_name = 'frontlink'

urlpatterns = [
    path('pull/', front_views.pull, name='pull'),
    path('ack/', front_views.ack, name='ack'),
    path('push/', front_views.push, name='push'),
    path('file/', front_views.file, name='file'),
    path('health/', front_views.health, name='health'),
]
