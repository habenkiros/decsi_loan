from django.urls import path

from branch_queue import views

app_name = 'branch_queue'

# Public (customer) pages
public_urlpatterns = [
    path('queue/', views.join, name='join'),
    path('queue/slots/', views.slots, name='slots'),
    path('queue/t/<uuid:token>/', views.ticket_status, name='ticket_status'),
]

# Staff pages — under /hub/ like the rest of the staff hub
staff_urlpatterns = [
    path('hub/queue/board/', views.board, name='board'),
    path('hub/queue/tickets/<int:pk>/action/', views.ticket_action, name='ticket_action'),
    path('hub/queue/report/', views.report, name='report'),
]

urlpatterns = public_urlpatterns + staff_urlpatterns
