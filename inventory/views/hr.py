from decimal import Decimal

from django.contrib import messages
from django.db.models import Max
from django.shortcuts import aget_object_or_404, redirect, render

from ..models import Employee, Job
from .helpers import _parse_date, admin_required


# ═════════════════════════════════════════════════════════════
# Employees
# ═════════════════════════════════════════════════════════════
@admin_required
async def employees_view(request):
    q = request.GET.get('q', '').strip()
    qs = Employee.objects.select_related('job').order_by('employeename')
    if q:
        qs = qs.filter(employeename__icontains=q)
    employees = [e async for e in qs]
    return render(request, 'backoffice/hr/employees.html',
                  {'employees': employees, 'total_employees': len(employees), 'q': q})


async def employee_form_view(request, employeeid=None):
    employee = None
    if employeeid is not None:
        employee = await aget_object_or_404(Employee, employeeid=employeeid)

    jobs = [j async for j in Job.objects.order_by('job_title')]
    errors = []

    if request.method == 'POST':
        form = {k: (request.POST.get(k) or '').strip() for k in
                ('employeename', 'gender', 'birthdate', 'job', 'address')}

        if not form['employeename']:
            errors.append("Employee name is required.")
        birthdate = _parse_date(form['birthdate']) if form['birthdate'] else None
        if form['birthdate'] and birthdate is None:
            errors.append("Birth date is not valid.")

        if not errors:
            job = None
            if form['job'].isdigit():
                job = await Job.objects.filter(pk=int(form['job'])).afirst()

            new = employee is None
            if new:
                max_no = (await Employee.objects.aaggregate(m=Max('employeeid')))['m'] or 0
                employee = Employee(employeeid=max_no + 1)

            employee.employeename = form['employeename']
            employee.gender = form['gender'] or None
            employee.birthdate = birthdate
            employee.job = job
            employee.address = form['address'] or None
            await employee.asave(force_insert=new)

            messages.success(request, "Employee saved.")
            return redirect('employees')
    else:
        form = {}
        if employee:
            form = {
                'employeename': employee.employeename,
                'gender': employee.gender or '',
                'birthdate': employee.birthdate.isoformat() if employee.birthdate else '',
                'job': str(employee.job_id) if employee.job_id else '',
                'address': employee.address or '',
            }

    return render(request, 'backoffice/hr/employee_form.html',
                  {'form': form, 'errors': errors, 'jobs': jobs, 'employee': employee})


async def delete_employee_view(request, employeeid):
    if request.method == 'POST':
        employee = await aget_object_or_404(Employee, employeeid=employeeid)
        await employee.adelete()
        messages.success(request, "Employee deleted.")
    return redirect('employees')


# ═════════════════════════════════════════════════════════════
# Jobs
# ═════════════════════════════════════════════════════════════
async def jobs_view(request):
    jobs = [j async for j in Job.objects.order_by('job_title')]
    editing = None
    edit_id = request.GET.get('edit', '')
    if edit_id.isdigit():
        editing = next((j for j in jobs if j.job_id == int(edit_id)), None)
    return render(request, 'backoffice/hr/jobs.html', {'jobs': jobs, 'editing': editing})


async def job_save_view(request, job_id=None):
    if request.method != 'POST':
        return redirect('jobs')

    title = (request.POST.get('job_title') or '').strip()
    try:
        min_salary = Decimal(request.POST['min_salary']) if request.POST.get('min_salary') else None
        max_salary = Decimal(request.POST['max_salary']) if request.POST.get('max_salary') else None
    except Exception:
        messages.error(request, "Salary must be a number.")
        return redirect('jobs')

    if not title:
        messages.error(request, "Job title is required.")
        return redirect('jobs')
    if min_salary and max_salary and min_salary > max_salary:
        messages.error(request, "Minimum salary cannot be higher than maximum.")
        return redirect('jobs')

    if job_id is not None:
        job = await Job.objects.filter(pk=job_id).afirst()
        if job is None:
            messages.error(request, "Job not found.")
            return redirect('jobs')
        new = False
    else:
        if await Job.objects.filter(job_title__iexact=title).aexists():
            messages.error(request, "That job already exists.")
            return redirect('jobs')
        max_no = (await Job.objects.aaggregate(m=Max('job_id')))['m'] or 0
        job = Job(job_id=max_no + 1)
        new = True

    job.job_title, job.min_salary, job.max_salary = title, min_salary, max_salary
    await job.asave(force_insert=new)
    messages.success(request, "Job saved.")
    return redirect('jobs')


async def delete_job_view(request, job_id):
    if request.method == 'POST':
        try:
            job = await aget_object_or_404(Job, job_id=job_id)
            await job.adelete()
            messages.success(request, "Job deleted.")
        except Exception:
            messages.error(request, "This job cannot be deleted.")
    return redirect('jobs')