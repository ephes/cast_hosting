from django.http import HttpResponse
from django.urls import path

urlpatterns = [path("probe/", lambda request: HttpResponse("another site"), name="probe")]
