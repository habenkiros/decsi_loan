from django.urls import path

from group_lending import views

app_name = 'group_lending'

urlpatterns = [
    path('groups/', views.group_list, name='group_list'),
    path('groups/<int:pk>/', views.group_detail, name='group_detail'),
    path('groups/applications/<int:pk>/', views.application_detail, name='application_detail'),
]
