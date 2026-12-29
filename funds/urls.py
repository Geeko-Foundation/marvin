from django.urls import path

from funds import views

app_name = 'funds'

urlpatterns = [
    path('', views.overview, name='overview'),
    path('accounts/<int:pk>/', views.account_detail, name='account'),
    path('for/<str:app_label>/<str:model>/<int:pk>/', views.for_owner, name='owner'),
    path('for/<str:app_label>/<str:model>/<int:pk>/open/', views.open_account, name='open_account'),
    path('accounts/<int:pk>/fund/', views.fund, name='fund'),
    path('accounts/<int:pk>/close/', views.close, name='close'),
    path('accounts/<int:pk>/return-excess/', views.return_excess, name='return_excess'),
    path('main-accounts/', views.main_accounts, name='main_accounts'),
    path('main-accounts/set/', views.set_main, name='set_main'),
    path('setup/', views.setup_pick, name='setup_pick'),
    path('setup/<str:app_label>/<str:model>/<int:pk>/', views.setup, name='setup'),
    path('suspense/', views.suspense, name='suspense'),
    path('pool/', views.pool, name='pool'),
    path('pool/new/', views.pool_create, name='pool_create'),
    path('pool/add/', views.pool_add, name='pool_add'),
    path('reconciliation/', views.reconciliation, name='reconciliation'),
    path('reconciliation/run/', views.reconcile_now, name='reconcile_now'),
    path('reconciliation/lines/<int:pk>/correct/', views.reconcile_correct, name='reconcile_correct'),
]
