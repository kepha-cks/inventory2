from flask import render_template, redirect, url_for, flash, request, jsonify, make_response
from flask_login import login_required, current_user
from datetime import datetime, timedelta
from sqlalchemy import func, desc, and_
from io import BytesIO
import pandas as pd
from reportlab.lib.pagesizes import letter, landscape, A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image, PageBreak, KeepTogether
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
import openpyxl
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment, NamedStyle
from openpyxl.utils import get_column_letter
from openpyxl.formatting.rule import CellIsRule
import tempfile
import os

from app import db
from app.models import Product, StockAddition, Sale, User
from app.admin.forms import ProductForm, StockAdditionForm, ReportForm
from app.admin import bp

@bp.route('/stock-details/<int:product_id>')
@login_required
def stock_details(product_id):
    # Get the product
    product = Product.query.get(product_id)
    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for('admin.stock_movement'))

    # Fetch stock additions and sales
    additions = StockAddition.query.filter_by(product_id=product_id).order_by(StockAddition.date_added.desc()).all()
    sales = Sale.query.filter_by(product_id=product_id).order_by(Sale.timestamp.desc()).all()

    return render_template(
        'admin/stock/stock_details.html',
        product=product,
        additions=additions,
        sales=sales
    )

# Create a custom PageTemplate for footer
class FooterPageTemplate(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        canvas.Canvas.__init__(self, *args, **kwargs)

    def footer(self, doc):
        # Save the state
        self.saveState()

        # Footer
        footer = Paragraph("© KERON MOTORS LTD | Contact: +256 783170177 | Location: Jinja | Mbarara | Masaka",
                          getSampleStyleSheet()['Normal'])
        footer.wrap(doc.width, doc.bottomMargin)
        footer.drawOn(self, doc.leftMargin, doc.bottomMargin)

        # Page number
        self.setFont('Helvetica', 9)
        self.setFillColor(colors.black)
        self.drawRightString(doc.pagesize[0] - doc.rightMargin,
                            doc.bottomMargin,
                            f"Page {self.getPageNumber()}")

        # Restore the state
        self.restoreState()

# Custom DocTemplate with footer
class DocTemplateWithFooter(SimpleDocTemplate):
    def __init__(self, *args, **kwargs):
        SimpleDocTemplate.__init__(self, *args, **kwargs)

    def afterPage(self):
        # Add footer to each page
        canvas = self.canv
        canvas.saveState()

        # Footer line
        canvas.setStrokeColorRGB(0.8, 0.8, 0.8)
        canvas.setLineWidth(1)
        canvas.line(self.leftMargin, self.bottomMargin + 0.5 * inch,
                   self.pagesize[0] - self.rightMargin, self.bottomMargin + 0.5 * inch)

        # Footer text
        canvas.setFont('Helvetica', 9)
        canvas.setFillColorRGB(0, 0, 0)
        canvas.drawString(self.leftMargin, self.bottomMargin + 0.2 * inch,
                          "© Copyright CKS Tech | Contact: +256 755261254 | Email: kephacheps55@gmail.com")

        # Page number
        canvas.drawRightString(self.pagesize[0] - self.rightMargin,
                              self.bottomMargin + 0.2 * inch,
                              f"Page {self.page}")

        canvas.restoreState()

@bp.route('/edit_product/<int:product_id>', methods=['GET', 'POST'])
@login_required
def edit_product(product_id):
    product = Product.query.get_or_404(product_id)
    form = ProductForm(obj=product)  # Initialize form with product data

    if form.validate_on_submit():
        # Update product with form data
        form.populate_obj(product)
        db.session.commit()

        flash('Product updated successfully!', 'success')
        return redirect(url_for('admin.products'))

    return render_template('admin/add_product.html', form=form, product=product, is_edit=True)

@bp.before_request
def admin_required():
    if not current_user.is_authenticated or not current_user.is_admin():
        flash('Admin access required!', 'danger')
        return redirect(url_for('auth.login'))

@bp.route('/dashboard')
@login_required
def dashboard():
    # Calculate statistics
    total_products = Product.query.count()
    total_stock_value = db.session.query(func.sum(Product.quantity_in_stock * Product.cost_price)).scalar() or 0
    total_sales = db.session.query(func.sum(Sale.total_amount)).scalar() or 0
    low_stock_products = Product.query.filter(Product.quantity_in_stock < 10).count()

    # Sales summary for last 30 days
    thirty_days_ago = datetime.utcnow() - timedelta(days=30)
    recent_sales = Sale.query.filter(Sale.timestamp >= thirty_days_ago).count()

    # Best selling products
    best_sellers = db.session.query(
        Product.name,
        func.sum(Sale.quantity_sold).label('total_sold')
    ).join(Sale).group_by(Product.id).order_by(desc('total_sold')).limit(5).all()

    # Recent sales activities
    recent_activities = Sale.query.order_by(desc(Sale.timestamp)).limit(10).all()

    # Low stock products
    low_stock = Product.query.filter(Product.quantity_in_stock < 10).all()

    # Sales data for chart (last 7 days)
    seven_days_ago = datetime.utcnow() - timedelta(days=7)
    sales_chart_data = db.session.query(
        func.date(Sale.timestamp).label('date'),
        func.sum(Sale.total_amount).label('total')
    ).filter(Sale.timestamp >= seven_days_ago).group_by(func.date(Sale.timestamp)).all()

    dates = [str(item.date) for item in sales_chart_data]
    amounts = [float(item.total) for item in sales_chart_data]

    return render_template('admin/dashboard.html',
                         total_products=total_products,
                         total_stock_value=total_stock_value,
                         total_sales=total_sales,
                         low_stock_products=low_stock_products,
                         recent_sales=recent_sales,
                         best_sellers=best_sellers,
                         recent_activities=recent_activities,
                         low_stock=low_stock,
                         dates=dates,
                         amounts=amounts)

@bp.route('/stock_movement')
@login_required
def stock_movement():
    # Get all products
    products = Product.query.all()

    stock_data = []
    for product in products:
        # Calculate opening stock (initial stock when product was first added)
        opening_stock = 0

        # Get all stock additions for this product
        stock_additions = StockAddition.query.filter_by(product_id=product.id).all()
        total_added = sum([sa.quantity_added for sa in stock_additions])

        # Get the date of the last stock addition
        last_added_date = None
        if stock_additions:
            last_added_date = max([sa.date_added for sa in stock_additions])

        # Get all sales for this product
        sales = Sale.query.filter_by(product_id=product.id).all()
        total_sold = sum([s.quantity_sold for s in sales])

        # Calculate current balance
        current_balance = opening_stock + total_added - total_sold

        stock_data.append({
            'product': product,
            'opening_stock': opening_stock,
            'total_added': total_added,
            'total_sold': total_sold,
            'current_balance': current_balance,
            'last_added_date': last_added_date  # Add this new field
        })

    return render_template('admin/stock_movement.html', stock_data=stock_data)

@bp.route('/products')
@login_required
def products():
    products = Product.query.all()
    return render_template('admin/products.html', products=products)

@bp.route('/add_product', methods=['GET', 'POST'])
@login_required
def add_product():
    form = ProductForm()

    if form.validate_on_submit():
        product = Product(
            name=form.name.data,
            sku=form.sku.data,
            cost_price=form.cost_price.data,
            selling_price=form.selling_price.data,
            quantity_in_stock=form.quantity_in_stock.data,
            category=form.category.data,
            description=form.description.data,
            low_stock_threshold=form.low_stock_threshold.data
        )
        db.session.add(product)
        db.session.commit()
        flash('Product added successfully!', 'success')
        return redirect(url_for('admin.products'))

    return render_template('admin/add_product.html', form=form)

@bp.route('/add_stock', methods=['GET', 'POST'])
@login_required
def add_stock():
    form = StockAdditionForm()

    if form.validate_on_submit():
        product = Product.query.get(form.product_id.data)
        if product:
            # Track if prices were updated
            price_updated = False
            old_cost_price = product.cost_price
            old_selling_price = product.selling_price

            # Update prices if provided
            if form.cost_price.data and form.cost_price.data != product.cost_price:
                product.cost_price = form.cost_price.data
                price_updated = True

            if form.selling_price.data and form.selling_price.data != product.selling_price:
                product.selling_price = form.selling_price.data
                price_updated = True

            # Add stock
            stock_addition = StockAddition(
                product_id=product.id,
                quantity_added=form.quantity.data,
                added_by=current_user.id,
                old_cost_price=old_cost_price,
                old_selling_price=old_selling_price,
                new_cost_price=form.cost_price.data if form.cost_price.data else None,
                new_selling_price=form.selling_price.data if form.selling_price.data else None,
                price_change_reason=form.reason.data if price_updated else None
            )
            db.session.add(stock_addition)

            # Update product quantity
            product.quantity_in_stock += form.quantity.data
            db.session.commit()

            # Create appropriate success message
            if price_updated:
                if form.cost_price.data and form.selling_price.data:
                    flash(f'Successfully added {form.quantity.data} units to {product.name} and updated both prices!', 'success')
                elif form.cost_price.data:
                    flash(f'Successfully added {form.quantity.data} units to {product.name} and updated cost price from UGX{old_cost_price:.2f} to UGX{form.cost_price.data:.2f}!', 'success')
                elif form.selling_price.data:
                    flash(f'Successfully added {form.quantity.data} units to {product.name} and updated selling price from UGX{old_selling_price:.2f} to UGX{form.selling_price.data:.2f}!', 'success')
            else:
                flash(f'Successfully added {form.quantity.data} units to {product.name}!', 'success')

            return redirect(url_for('admin.products'))

    return render_template('admin/add_stock.html', form=form)

@bp.route('/search_products')
@login_required
def search_products():
    query = request.args.get('query', '').strip()

    if not query:
        return redirect(url_for('admin.products'))

    # Search for products by name or SKU
    products = Product.query.filter(
        db.or_(
            Product.name.contains(query),
            Product.sku.contains(query)
        )
    ).all()

    return render_template('admin/search_results.html',
                         products=products,
                         query=query,
                         search_type='admin')

@bp.route('/advanced_search')
@login_required
def advanced_search():
    query = request.args.get('query', '').strip()
    category = request.args.get('category', '')
    min_stock = request.args.get('min_stock', type=int)
    max_price = request.args.get('max_price', type=float)
    min_price = request.args.get('min_price', type=float)
    in_stock_only = request.args.get('in_stock_only') == 'on'

    # Build the query
    filters = []

    if query:
        filters.append(
            db.or_(
                Product.name.contains(query),
                Product.sku.contains(query)
            )
        )

    if category:
        filters.append(Product.category == category)

    if min_stock is not None:
        filters.append(Product.quantity_in_stock >= min_stock)

    if max_price is not None:
        filters.append(Product.selling_price <= max_price)

    if min_price is not None:
        filters.append(Product.selling_price >= min_price)

    if in_stock_only:
        filters.append(Product.quantity_in_stock > 0)

    # Apply all filters
    products = Product.query.filter(db.and_(*filters)).all() if filters else Product.query.all()

    return render_template('admin/advanced_search_results.html',
                         products=products,
                         query=query,
                         category=category,
                         min_stock=min_stock,
                         max_price=max_price,
                         min_price=min_price,
                         in_stock_only=in_stock_only)

@bp.route('/stock_history/<int:product_id>')
@login_required
def stock_history(product_id):
    product = Product.query.get_or_404(product_id)

    # Get all stock additions for this product
    stock_additions = StockAddition.query.filter_by(product_id=product_id).order_by(StockAddition.date_added.desc()).all()

    return render_template('admin/stock_history.html', product=product, stock_additions=stock_additions)

@bp.route('/sales')
@login_required
def sales():
    sales = Sale.query.order_by(desc(Sale.timestamp)).all()
    return render_template('admin/sales.html', sales=sales)

@bp.route('/reports')
@login_required
def reports():
    form = ReportForm()
    return render_template('admin/reports.html', form=form)

@bp.route('/generate_report/<report_type>', methods=['POST'])
@login_required
def generate_report(report_type):
    form = ReportForm()
    if not form.validate_on_submit():
        flash('Invalid date range selected', 'danger')
        return redirect(url_for('admin.reports'))

    start_date = form.start_date.data
    end_date = form.end_date.data
    export_format = request.form.get('export_format', 'pdf')  # Get export format from form

    if report_type == 'sales':
        if export_format == 'excel':
            return generate_sales_excel(start_date, end_date)
        else:
            return generate_sales_report(start_date, end_date)
    elif report_type == 'stock':
        if export_format == 'excel':
            return generate_stock_excel(start_date, end_date)
        else:
            return generate_stock_report(start_date, end_date)
    else:
        flash('Invalid report type', 'danger')
        return redirect(url_for('admin.reports'))

def generate_sales_report(start_date, end_date):
    # Query individual sales records (not grouped)
    sales_data = db.session.query(
        Sale.id,
        Product.name.label('product_name'),
        Product.sku,
        Product.category,
        Product.cost_price,
        Sale.quantity_sold,
        Sale.price_per_unit,
        Sale.total_amount,
        Sale.timestamp,
        User.username.label('employee'),
        (Sale.price_per_unit - Product.cost_price).label('profit_per_unit')
    ).join(Product).join(User).filter(
        and_(Sale.timestamp >= start_date, Sale.timestamp <= end_date)
    ).order_by(Product.name, Sale.timestamp).all()  # Sort by product name, then by date

    # Generate PDF
    buffer = BytesIO()
    doc = DocTemplateWithFooter(
        buffer,
        pagesize=landscape(A4),
        leftMargin=0.3*inch,
        rightMargin=0.3*inch,
        topMargin=0.5*inch,
        bottomMargin=1.0*inch
    )

    # Container for the 'Flowable' objects
    elements = []

    # Get styles
    styles = getSampleStyleSheet()

    # Custom styles
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=16,
        spaceAfter=6,
        alignment=TA_CENTER,
        textColor=colors.black
    )

    subtitle_style = ParagraphStyle(
        'CustomSubtitle',
        parent=styles['Heading2'],
        fontSize=12,
        spaceAfter=6,
        alignment=TA_CENTER,
        textColor=colors.black
    )

    # Company header
    header_style = ParagraphStyle(
        'Header',
        parent=styles['Normal'],
        fontSize=10,
        spaceAfter=4,
        alignment=TA_CENTER,
        textColor=colors.black
    )

    # Product separator style
    product_separator_style = ParagraphStyle(
        'ProductSeparator',
        parent=styles['Normal'],
        fontSize=10,
        spaceBefore=8,
        spaceAfter=4,
        textColor=colors.black,
        fontName='Helvetica-Bold',
        backColor=colors.lightgrey
    )

    # Add company header
    elements.append(Paragraph("CKS BUSINESS MANAGEMENT SYSTEM", header_style))

    # Add title
    elements.append(Paragraph("SALES REPORT", title_style))
    elements.append(Paragraph(f"Period: {start_date.strftime('%B %d, %Y')} to {end_date.strftime('%B %d, %Y')}", subtitle_style))

    # Report generation info
    report_info_style = ParagraphStyle(
        'ReportInfo',
        parent=styles['Normal'],
        fontSize=9,
        alignment=TA_RIGHT,
        textColor=colors.black
    )

    elements.append(Paragraph(f"Generated on: {datetime.now().strftime('%B %d, %Y at %I:%M %p')}", report_info_style))
    elements.append(Paragraph(f"Generated by: {current_user.username}", report_info_style))
    elements.append(Spacer(1, 0.1*inch))

    # Summary section
    elements.append(Paragraph("REPORT SUMMARY", subtitle_style))

    # Calculate summary data
    total_sales = sum([sale.total_amount for sale in sales_data])
    total_quantity = sum([sale.quantity_sold for sale in sales_data])
    total_transactions = len(sales_data)
    total_profit = sum([sale.profit_per_unit * sale.quantity_sold for sale in sales_data])
    unique_products = len(set(sale.product_name for sale in sales_data))

    # Create summary table with two columns
    summary_data = [
        ['Total Sales Amount', f'UGX {total_sales:,.2f}'],
        ['Total Units Sold', f'{total_quantity:,} units'],
        ['Number of Transactions', f'{total_transactions:,}'],
        ['Unique Products Sold', f'{unique_products}'],
        ['Total Profit', f'UGX {total_profit:,.2f}']
    ]

    summary_table = Table(summary_data, colWidths=[2.5*inch, 2.5*inch])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('TEXTCOLOR', (0, 0), (-1, -1), colors.black),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('LEFTPADDING', (0, 0), (-1, -1), 5),
        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ('GRID', (0, 0), (-1, -1), 1, colors.black)
    ]))

    elements.append(summary_table)
    elements.append(Spacer(1, 0.1*inch))

    # Sales details section
    elements.append(Paragraph("SALES DETAILS", subtitle_style))

    if sales_data:
        # Create table headers
        headers = ['Date', 'Product', 'SKU', 'Category', 'Qty', 'Price/Unit', 'Cost/Unit', 'Total', 'Profit', 'Employee']
        
        # Group sales by product
        current_product = None
        product_sales = []
        
        for sale in sales_data:
            # If this is a new product, create a table for the previous product
            if current_product is not None and sale.product_name != current_product:
                # Create table for this product group
                create_product_table(elements, product_sales, headers, styles, product_separator_style)
                product_sales = []
            
            # Add sale to current product group
            product_sales.append(sale)
            current_product = sale.product_name
        
        # Create table for the last product group
        if product_sales:
            create_product_table(elements, product_sales, headers, styles, product_separator_style)
    else:
        elements.append(Paragraph("No sales data found for the selected period.", styles["Normal"]))

    # Build the PDF
    doc.build(elements)

    # Get the value of the BytesIO buffer
    buffer.seek(0)

    # Create the response
    response = make_response(buffer.getvalue())
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=sales_report_{start_date.strftime("%Y%m%d")}_to_{end_date.strftime("%Y%m%d")}.pdf'

    return response

def create_product_table(elements, product_sales, headers, styles, product_separator_style):
    """Helper function to create a table for a product group"""
    # Add product name as a separator
    elements.append(Paragraph(product_sales[0].product_name, product_separator_style))
    
    # Create table data
    data = [headers]
    
    for sale in product_sales:
        # Calculate profit for this sale
        total_profit = sale.profit_per_unit * sale.quantity_sold
        
        # Create table row
        data.append([
            Paragraph(sale.timestamp.strftime('%Y-%m-%d %H:%M'), styles['Normal']),
            Paragraph(sale.product_name, styles['Normal']),
            Paragraph(sale.sku, styles['Normal']),
            Paragraph(sale.category, styles['Normal']),
            Paragraph(str(sale.quantity_sold), styles['Normal']),
            Paragraph(f'UGX {sale.price_per_unit:,.2f}', styles['Normal']),
            Paragraph(f'UGX {sale.cost_price:,.2f}', styles['Normal']),
            Paragraph(f'UGX {sale.total_amount:,.2f}', styles['Normal']),
            Paragraph(f'UGX {total_profit:,.2f}', styles['Normal']),
            Paragraph(sale.employee, styles['Normal'])
        ])
    
    # Create table with optimized column widths
    table = Table(data, colWidths=[1.2*inch, 1.5*inch, 0.7*inch, 0.7*inch, 0.5*inch, 0.8*inch, 0.8*inch, 0.9*inch, 0.9*inch, 1.0*inch])
    
    # Style the table
    table_style = TableStyle([
        # Header styling
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 8),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 3),
        ('TOPPADDING', (0, 0), (-1, 0), 3),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
        
        # Data styling
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 7),
        ('ALIGN', (0, 1), (0, -1), 'LEFT'),
        ('ALIGN', (4, 1), (-1, -1), 'RIGHT'),
        ('ALIGN', (1, 1), (3, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 2),
        ('TOPPADDING', (0, 1), (-1, -1), 2),
        ('LEFTPADDING', (0, 1), (-1, -1), 2),
        ('RIGHTPADDING', (0, 1), (-1, -1), 2)
    ])
    table.setStyle(table_style)
    
    # Add the table to elements
    elements.append(table)
    elements.append(Spacer(1, 0.1*inch))

def generate_stock_report(start_date, end_date):
    # Query stock additions
    stock_data = db.session.query(
        StockAddition.id,
        Product.name.label('product_name'),
        Product.sku,
        Product.category,
        StockAddition.quantity_added,
        StockAddition.date_added,
        User.username.label('added_by'),
        StockAddition.old_cost_price,
        StockAddition.new_cost_price,
        StockAddition.old_selling_price,
        StockAddition.new_selling_price,
        StockAddition.price_change_reason
    ).join(Product).join(User).filter(
        and_(StockAddition.date_added >= start_date, StockAddition.date_added <= end_date)
    ).all()

    # Current stock levels
    current_stock = Product.query.all()

    # Generate PDF
    buffer = BytesIO()
    doc = DocTemplateWithFooter(
        buffer,
        pagesize=A4,  # Changed to A4 portrait to match the example
        leftMargin=0.5*inch,
        rightMargin=0.5*inch,
        topMargin=0.5*inch,  # Reduced top margin
        bottomMargin=1.0*inch  # Increased bottom margin for footer
    )

    # Container for the 'Flowable' objects
    elements = []

    # Get styles
    styles = getSampleStyleSheet()

    # Custom styles with reduced spacing
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=18,
        spaceAfter=8,  # Reduced space after
        alignment=TA_CENTER,
        textColor=colors.black
    )

    subtitle_style = ParagraphStyle(
        'CustomSubtitle',
        parent=styles['Heading2'],
        fontSize=14,
        spaceAfter=8,  # Reduced space after
        alignment=TA_CENTER,
        textColor=colors.black
    )

    # Company header
    header_style = ParagraphStyle(
        'Header',
        parent=styles['Normal'],
        fontSize=12,
        spaceAfter=6,  # Reduced space after
        alignment=TA_CENTER,
        textColor=colors.black
    )

    # Add company header
    elements.append(Paragraph("CKS BUSINESS MANAGEMENT SYSTEM", header_style))

    # Add title
    elements.append(Paragraph("STOCK MOVEMENT REPORT", title_style))
    elements.append(Paragraph(f"Period: {start_date.strftime('%B %d, %Y')} to {end_date.strftime('%B %d, %Y')}", subtitle_style))

    # Report generation info
    report_info_style = ParagraphStyle(
        'ReportInfo',
        parent=styles['Normal'],
        fontSize=10,
        alignment=TA_RIGHT,
        textColor=colors.black
    )

    elements.append(Paragraph(f"Generated on: {datetime.now().strftime('%B %d, %Y at %I:%M %p')}", report_info_style))
    elements.append(Paragraph(f"Generated by: {current_user.username}", report_info_style))
    elements.append(Spacer(1, 0.1*inch))  # Reduced spacer

    # Summary section
    elements.append(Paragraph("REPORT SUMMARY", subtitle_style))

    # Calculate summary data
    total_products = len(current_stock)
    total_stock_value = sum([product.quantity_in_stock * product.cost_price for product in current_stock])
    total_stock_units = sum([product.quantity_in_stock for product in current_stock])
    total_additions = len(stock_data)
    total_added_units = sum([stock.quantity_added for stock in stock_data])

    # Create summary table with two columns
    summary_data = [
        ['Total Products', f'{total_products}'],
        ['Total Stock Value', f'UGX {total_stock_value:,.2f}'],
        ['Total Stock Units', f'{total_stock_units}'],
        ['Total Stock Additions', f'{total_additions}'],
        ['Total Units Added', f'{total_added_units}']
    ]

    summary_table = Table(summary_data, colWidths=[2.5*inch, 2.5*inch])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
        ('TEXTCOLOR', (0, 0), (-1, -1), colors.black),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),  # Reduced padding
        ('TOPPADDING', (0, 0), (-1, -1), 4),     # Reduced padding
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('GRID', (0, 0), (-1, -1), 1, colors.black)
    ]))

    elements.append(summary_table)
    elements.append(Spacer(1, 0.1*inch))  # Reduced spacer

    # Stock additions section
    elements.append(Paragraph("STOCK ADDITIONS", subtitle_style))

    if stock_data:
        # Create stock additions table with Paragraph objects for text wrapping
        headers = ['ID', 'Product', 'SKU', 'Category', 'Qty Added', 'Date Added', 'Added By', 'Price Changes']
        data = [headers]

        for stock in stock_data:
            price_changes = ""
            if stock.old_cost_price != stock.new_cost_price and stock.new_cost_price is not None:
                price_changes += f"Cost UGX {stock.old_cost_price:.2f} → UGX {stock.new_cost_price:.2f}"
            if stock.old_selling_price != stock.new_selling_price and stock.new_selling_price is not None:
                if price_changes:
                    price_changes += "<br/>"
                price_changes += f"Sell: UGX {stock.old_selling_price:.2f} → UGX {stock.new_selling_price:.2f}"

            # Create Paragraph objects for better text wrapping
            data.append([
                Paragraph(str(stock.id), styles['Normal']),
                Paragraph(stock.product_name, styles['Normal']),
                Paragraph(stock.sku, styles['Normal']),
                Paragraph(stock.category, styles['Normal']),
                Paragraph(str(stock.quantity_added), styles['Normal']),
                Paragraph(stock.date_added.strftime('%Y-%m-%d %H:%M'), styles['Normal']),
                Paragraph(stock.added_by, styles['Normal']),
                Paragraph(price_changes, styles['Normal'])
            ])

        # Create table with proper styling
        table = Table(data, colWidths=[0.4*inch, 1.4*inch, 0.7*inch, 0.9*inch, 0.7*inch, 1.1*inch, 0.9*inch, 1.9*inch])

        # Define the table style once
        table_style = TableStyle([
            # Header styling
            ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 9),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 4),  # Reduced padding
            ('TOPPADDING', (0, 0), (-1, 0), 4),     # Reduced padding
            ('LEFTPADDING', (0, 0), (-1, -1), 3),   # Reduced padding
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),  # Reduced padding

            # Data styling
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 8),
            ('ALIGN', (0, 1), (0, -1), 'CENTER'),
            ('ALIGN', (4, 1), (4, -1), 'CENTER'),
            ('ALIGN', (5, 1), (6, -1), 'CENTER'),
            ('ALIGN', (1, 1), (3, -1), 'LEFT'),
            ('ALIGN', (7, 1), (7, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 3),  # Reduced padding
            ('TOPPADDING', (0, 1), (-1, -1), 3),     # Reduced padding
            ('LEFTPADDING', (0, 1), (-1, -1), 3),   # Reduced padding
            ('RIGHTPADDING', (0, 1), (-1, -1), 3)   # Reduced padding
        ])
        table.setStyle(table_style)

        # Split table into chunks to prevent footer overlap
        # Calculate how many rows can fit on a page
        max_rows_per_page = 25  # Adjust based on testing

        # Split the data into chunks
        data_chunks = [data[i:i + max_rows_per_page] for i in range(0, len(data), max_rows_per_page)]

        for i, chunk in enumerate(data_chunks):
            if i > 0:  # Add page break for subsequent chunks
                elements.append(PageBreak())

            # Create table for this chunk
            chunk_table = Table(chunk, colWidths=[0.4*inch, 1.4*inch, 0.7*inch, 0.9*inch, 0.7*inch, 1.1*inch, 0.9*inch, 1.9*inch])

            # Apply the same styling
            chunk_table.setStyle(table_style)

            # Add the chunk table to elements
            elements.append(chunk_table)

        elements.append(Spacer(1, 0.1*inch))  # Reduced spacer

    # Current stock levels section
    elements.append(Paragraph("CURRENT STOCK LEVELS", subtitle_style))

    # Create current stock table with Paragraph objects for text wrapping
    headers = ['Product', 'SKU', 'Category', 'Current Stock', 'Cost Price', 'Selling Price', 'Total Value', 'Status']
    data = [headers]

    for product in current_stock:
        # Determine stock status
        if product.quantity_in_stock == 0:
            status = "Out of Stock"
            status_color = colors.red
        elif product.quantity_in_stock <= product.low_stock_threshold:
            status = "Low Stock"
            status_color = colors.orange
        else:
            status = "In Stock"
            status_color = colors.green

        # Create Paragraph objects for better text wrapping
        data.append([
            Paragraph(product.name, styles['Normal']),
            Paragraph(product.sku, styles['Normal']),
            Paragraph(product.category, styles['Normal']),
            Paragraph(str(product.quantity_in_stock), styles['Normal']),
            Paragraph(f'UGX {product.cost_price:,.2f}', styles['Normal']),
            Paragraph(f'UGX {product.selling_price:,.2f}', styles['Normal']),
            Paragraph(f'UGX {product.quantity_in_stock * product.cost_price:,.2f}', styles['Normal']),
            Paragraph(status, styles['Normal'])
        ])

    # Create table with proper styling
    table = Table(data, colWidths=[1.4*inch, 0.7*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch])

    # Define the table style once
    table_style = TableStyle([
        # Header styling
        ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.black),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 9),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 4),  # Reduced padding
        ('TOPPADDING', (0, 0), (-1, 0), 4),     # Reduced padding
        ('LEFTPADDING', (0, 0), (-1, -1), 3),   # Reduced padding
        ('RIGHTPADDING', (0, 0), (-1, -1), 3),  # Reduced padding

        # Data styling
        ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('ALIGN', (0, 1), (2, -1), 'LEFT'),
        ('ALIGN', (3, 1), (-1, -1), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('GRID', (0, 0), (-1, -1), 1, colors.black),
        ('BOTTOMPADDING', (0, 1), (-1, -1), 3),  # Reduced padding
        ('TOPPADDING', (0, 1), (-1, -1), 3),     # Reduced padding
        ('LEFTPADDING', (0, 1), (-1, -1), 3),   # Reduced padding
        ('RIGHTPADDING', (0, 1), (-1, -1), 3)   # Reduced padding
    ])
    table.setStyle(table_style)

    # Apply conditional formatting for stock status
    for i, row in enumerate(data[1:], start=1):
        if isinstance(row[7], Paragraph) and "Out of Stock" in row[7].text:
            table.setStyle(TableStyle([
                ('TEXTCOLOR', (7, i), (7, i), colors.red),
                ('FONTNAME', (7, i), (7, i), 'Helvetica-Bold')
            ]))
        elif isinstance(row[7], Paragraph) and "Low Stock" in row[7].text:
            table.setStyle(TableStyle([
                ('TEXTCOLOR', (7, i), (7, i), colors.orange),
                ('FONTNAME', (7, i), (7, i), 'Helvetica-Bold')
            ]))
        else:
            table.setStyle(TableStyle([
                ('TEXTCOLOR', (7, i), (7, i), colors.green),
                ('FONTNAME', (7, i), (7, i), 'Helvetica-Bold')
            ]))

    # Split table into chunks to prevent footer overlap
    # Calculate how many rows can fit on a page
    max_rows_per_page = 30  # Adjust based on testing

    # Split the data into chunks
    data_chunks = [data[i:i + max_rows_per_page] for i in range(0, len(data), max_rows_per_page)]

    for i, chunk in enumerate(data_chunks):
        if i > 0:  # Add page break for subsequent chunks
            elements.append(PageBreak())

        # Create table for this chunk
        chunk_table = Table(chunk, colWidths=[1.4*inch, 0.7*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch, 0.9*inch])

        # Apply the same styling
        chunk_table.setStyle(table_style)

        # Apply conditional formatting for stock status
        for j, row in enumerate(chunk[1:], start=1):
            if isinstance(row[7], Paragraph) and "Out of Stock" in row[7].text:
                chunk_table.setStyle(TableStyle([
                    ('TEXTCOLOR', (7, j), (7, j), colors.red),
                    ('FONTNAME', (7, j), (7, j), 'Helvetica-Bold')
                ]))
            elif isinstance(row[7], Paragraph) and "Low Stock" in row[7].text:
                chunk_table.setStyle(TableStyle([
                    ('TEXTCOLOR', (7, j), (7, j), colors.orange),
                    ('FONTNAME', (7, j), (7, j), 'Helvetica-Bold')
                ]))
            else:
                chunk_table.setStyle(TableStyle([
                    ('TEXTCOLOR', (7, j), (7, j), colors.green),
                    ('FONTNAME', (7, j), (7, j), 'Helvetica-Bold')
                ]))

        # Add the chunk table to elements
        elements.append(chunk_table)

    # Build the PDF
    doc.build(elements)

    # Get the value of the BytesIO buffer
    buffer.seek(0)

    # Create the response
    response = make_response(buffer.getvalue())
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=stock_report_{start_date.strftime("%Y%m%d")}_to_{end_date.strftime("%Y%m%d")}.pdf'

    return response

def generate_sales_excel(start_date, end_date):
    # Query individual sales records (not grouped)
    sales_data = db.session.query(
        Sale.id,
        Product.name.label('product_name'),
        Product.sku,
        Product.category,
        Product.cost_price,
        Sale.quantity_sold,
        Sale.price_per_unit,
        Sale.total_amount,
        Sale.timestamp,
        User.username.label('employee'),
        (Sale.price_per_unit - Product.cost_price).label('profit_per_unit')
    ).join(Product).join(User).filter(
        and_(Sale.timestamp >= start_date, Sale.timestamp <= end_date)
    ).order_by(Product.name, Sale.timestamp).all()  # Sort by product name, then by date

    # Create a temporary file
    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
    temp_file.close()

    # Create a workbook and select the active sheet
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales Report"

    # Define styles
    header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    header_fill = PatternFill(start_color='2E4057', end_color='2E4057', fill_type='solid')
    title_font = Font(name='Calibri', size=16, bold=True, color='2E4057')
    subtitle_font = Font(name='Calibri', size=12, bold=True, color='4A6572')
    data_font = Font(name='Calibri', size=10)
    currency_format = '#,##0.00'
    date_format = 'YYYY-MM-DD HH:MM'
    
    # Define a special style for profit
    profit_font = Font(name='Calibri', size=10, bold=True)
    profit_fill = PatternFill(start_color='E8F5E9', end_color='E8F5E9', fill_type='solid')  # Light green
    
    # Define a special style for product headers
    product_header_font = Font(name='Calibri', size=12, bold=True, color='FFFFFF')
    product_header_fill = PatternFill(start_color='4A6572', end_color='4A6572', fill_type='solid')  # Dark blue

    # Define borders
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )

    # Add company header
    ws.merge_cells('A1:K1')
    ws['A1'] = "KERON MOTORS LTD"
    ws['A1'].font = Font(name='Calibri', size=14, bold=True, color='546E7A')
    ws['A1'].alignment = Alignment(horizontal='center')

    # Add title
    ws.merge_cells('A2:K2')
    ws['A2'] = "SALES REPORT"
    ws['A2'].font = title_font
    ws['A2'].alignment = Alignment(horizontal='center')

    # Add period
    ws.merge_cells('A3:K3')
    ws['A3'] = f"Period: {start_date.strftime('%B %d, %Y')} to {end_date.strftime('%B %d, %Y')}"
    ws['A3'].font = subtitle_font
    ws['A3'].alignment = Alignment(horizontal='center')

    # Add report generation info
    ws['I4'] = "Generated on:"
    ws['I4'].font = Font(name='Calibri', size=10, color='546E7A')
    ws['J4'] = datetime.now().strftime('%B %d, %Y at %I:%M %p')
    ws['J4'].font = Font(name='Calibri', size=10)

    ws['I5'] = "Generated by:"
    ws['I5'].font = Font(name='Calibri', size=10, color='546E7A')
    ws['J5'] = current_user.username
    ws['J5'].font = Font(name='Calibri', size=10)

    # Add summary section
    ws['A7'] = "REPORT SUMMARY"
    ws['A7'].font = subtitle_font

    # Calculate summary data
    total_sales = sum([sale.total_amount for sale in sales_data])
    total_quantity = sum([sale.quantity_sold for sale in sales_data])
    total_transactions = len(sales_data)
    total_profit = sum([sale.profit_per_unit * sale.quantity_sold for sale in sales_data])
    unique_products = len(set(sale.product_name for sale in sales_data))

    # Create summary table
    summary_data = [
        ['Total Sales Amount', f'UGX {total_sales:,.2f}'],
        ['Total Units Sold', f'{total_quantity:,} units'],
        ['Number of Transactions', f'{total_transactions:,}'],
        ['Unique Products Sold', f'{unique_products}'],
        ['Total Profit', f'UGX {total_profit:,.2f}']
    ]

    # Add summary data to worksheet
    for i, (label, value) in enumerate(summary_data, start=8):
        ws[f'A{i}'] = label
        ws[f'A{i}'].font = Font(name='Calibri', size=11, bold=True)
        ws[f'B{i}'] = value
        ws[f'B{i}'].font = Font(name='Calibri', size=11)
        ws[f'B{i}'].number_format = currency_format if 'UGX' in value else 'General'
        
        # Highlight the total profit row
        if label == 'Total Profit':
            ws[f'A{i}'].fill = profit_fill
            ws[f'B{i}'].fill = profit_fill
            ws[f'A{i}'].font = profit_font
            ws[f'B{i}'].font = profit_font

    # Add sales details section
    start_row = 14
    ws[f'A{start_row}'] = "SALES DETAILS"
    ws[f'A{start_row}'].font = subtitle_font
    
    # Group sales by product
    current_product = None
    row = start_row + 2  # Start after the "SALES DETAILS" title and a spacer
    
    # Define headers for each product table
    headers = ['Date', 'Product', 'SKU', 'Category', 'Qty', 'Price/Unit', 'Cost/Unit', 'Total', 'Profit', 'Employee']
    
    for sale in sales_data:
        # If this is a new product, add a header row
        if current_product is None or sale.product_name != current_product:
            # Add some space before the new product
            row += 1
            
            # Add product name as a header
            ws.merge_cells(f'A{row}:I{row}')
            ws[f'A{row}'] = sale.product_name
            ws[f'A{row}'].font = product_header_font
            ws[f'A{row}'].fill = product_header_fill
            ws[f'A{row}'].alignment = Alignment(horizontal='center')
            
            # Move to the next row for the table headers
            row += 1
            
            # Add table headers for this product
            for i, header in enumerate(headers, start=1):
                cell = ws.cell(row=row, column=i, value=header)
                cell.font = header_font
                cell.fill = header_fill
                cell.border = thin_border
                cell.alignment = Alignment(horizontal='center')
            
            # Move to the next row for the data
            row += 1
            current_product = sale.product_name
        
        # Calculate profit for this sale
        total_profit = sale.profit_per_unit * sale.quantity_sold
        
        # Add the sale data
        ws.cell(row=row, column=1, value=sale.timestamp.strftime('%Y-%m-%d %H:%M')).font = data_font
        ws.cell(row=row, column=1).number_format = date_format
        ws.cell(row=row, column=2, value=sale.product_name).font = data_font
        ws.cell(row=row, column=3, value=sale.sku).font = data_font
        ws.cell(row=row, column=4, value=sale.category).font = data_font
        ws.cell(row=row, column=5, value=sale.quantity_sold).font = data_font
        ws.cell(row=row, column=5).number_format = '#,##0'
        ws.cell(row=row, column=6, value=sale.price_per_unit).font = data_font
        ws.cell(row=row, column=6).number_format = currency_format
        ws.cell(row=row, column=7, value=sale.cost_price).font = data_font
        ws.cell(row=row, column=7).number_format = currency_format
        ws.cell(row=row, column=8, value=sale.total_amount).font = data_font
        ws.cell(row=row, column=8).number_format = currency_format
        ws.cell(row=row, column=9, value=total_profit).font = profit_font
        ws.cell(row=row, column=9).number_format = currency_format
        ws.cell(row=row, column=9).fill = profit_fill
        ws.cell(row=row, column=10, value=sale.employee).font = data_font

        # Add borders to data cells
        for j in range(1, 11):
            ws.cell(row=row, column=j).border = thin_border
        
        # Move to the next row
        row += 1

    # Auto-adjust column widths based on content
    for column in ws.columns:
        max_length = 0
        column_letter = get_column_letter(column[0].column)

        for cell in column:
            if cell.value:
                try:
                    # For numbers, use a reasonable width
                    if isinstance(cell.value, (int, float)):
                        cell_length = 12
                    else:
                        cell_length = len(str(cell.value))

                    if cell_length > max_length:
                        max_length = cell_length
                except:
                    pass

        # Set the column width with some padding
        adjusted_width = (max_length + 2) * 1.2
        ws.column_dimensions[column_letter].width = min(adjusted_width, 50)  # Cap at 50 to prevent overly wide columns

    # Set row height for better readability
    for r in ws.iter_rows(min_row=start_row+1, max_row=ws.max_row):
        for cell in r:
            ws.row_dimensions[cell.row].height = 20  # Set row height

    # Add footer
    footer_row = ws.max_row + 2
    ws.merge_cells(f'A{footer_row}:K{footer_row}')
    ws[f'A{footer_row}'] = "© KERON MOTORS LTD | Contact: +256 783170177 | Location: Jinja | Mbarara | Masaka"
    ws[f'A{footer_row}'].font = Font(name='Calibri', size=9, color='546E7A')
    ws[f'A{footer_row}'].alignment = Alignment(horizontal='center')

    # Save the workbook with error handling
    try:
        wb.save(temp_file.name)
    except Exception as e:
        # If there's an error saving the file, create a new temp file
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
        temp_file.close()
        wb.save(temp_file.name)

    # Read the file and create response
    with open(temp_file.name, 'rb') as f:
        file_data = f.read()

    # Delete the temporary file
    os.unlink(temp_file.name)

    # Create the response
    response = make_response(file_data)
    response.headers['Content-Type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    response.headers['Content-Disposition'] = f'attachment; filename=sales_report_{start_date.strftime("%Y%m%d")}_to_{end_date.strftime("%Y%m%d")}.xlsx'

    return response

def generate_stock_excel(start_date, end_date):
    # Query stock additions
    stock_data = db.session.query(
        StockAddition.id,
        Product.name.label('product_name'),
        Product.sku,
        Product.category,
        StockAddition.quantity_added,
        StockAddition.date_added,
        User.username.label('added_by'),
        StockAddition.old_cost_price,
        StockAddition.new_cost_price,
        StockAddition.old_selling_price,
        StockAddition.new_selling_price,
        StockAddition.price_change_reason
    ).join(Product).join(User).filter(
        and_(StockAddition.date_added >= start_date, StockAddition.date_added <= end_date)
    ).all()

    # Current stock levels
    current_stock = Product.query.all()

    # Create a temporary file
    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
    temp_file.close()

    # Create a workbook and select the active sheet
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Stock Movement Report"

    # Define styles
    header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    header_fill = PatternFill(start_color='2E4057', end_color='2E4057', fill_type='solid')
    title_font = Font(name='Calibri', size=16, bold=True, color='2E4057')
    subtitle_font = Font(name='Calibri', size=12, bold=True, color='4A6572')
    data_font = Font(name='Calibri', size=10)
    currency_format = '#,##0.00'
    date_format = 'YYYY-MM-DD HH:MM'
    
    # Define borders
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )

    # Add company header
    ws.merge_cells('A1:L1')
    ws['A1'] = "KERON MOTORS LTD"
    ws['A1'].font = Font(name='Calibri', size=14, bold=True, color='546E7A')
    ws['A1'].alignment = Alignment(horizontal='center')

    # Add title
    ws.merge_cells('A2:L2')
    ws['A2'] = "STOCK MOVEMENT REPORT"
    ws['A2'].font = title_font
    ws['A2'].alignment = Alignment(horizontal='center')

    # Add period
    ws.merge_cells('A3:L3')
    ws['A3'] = f"Period: {start_date.strftime('%B %d, %Y')} to {end_date.strftime('%B %d, %Y')}"
    ws['A3'].font = subtitle_font
    ws['A3'].alignment = Alignment(horizontal='center')

    # Add report generation info
    ws['J4'] = "Generated on:"
    ws['J4'].font = Font(name='Calibri', size=10, color='546E7A')
    ws['K4'] = datetime.now().strftime('%B %d, %Y at %I:%M %p')
    ws['K4'].font = Font(name='Calibri', size=10)

    ws['J5'] = "Generated by:"
    ws['J5'].font = Font(name='Calibri', size=10, color='546E7A')
    ws['K5'] = current_user.username
    ws['K5'].font = Font(name='Calibri', size=10)

    # Add summary section
    ws['A7'] = "REPORT SUMMARY"
    ws['A7'].font = subtitle_font

    # Calculate summary data
    total_products = len(current_stock)
    total_stock_value = sum([product.quantity_in_stock * product.cost_price for product in current_stock])
    total_stock_units = sum([product.quantity_in_stock for product in current_stock])
    total_additions = len(stock_data)
    total_added_units = sum([stock.quantity_added for stock in stock_data])

    # Create summary table
    summary_data = [
        ['Total Products', f'{total_products:,}'],
        ['Total Stock Value', f'UGX {total_stock_value:,.2f}'],
        ['Total Stock Units', f'{total_stock_units:,}'],
        ['Total Stock Additions', f'{total_additions:,}'],
        ['Total Units Added', f'{total_added_units:,}']
    ]

    # Add summary data to worksheet
    for i, (label, value) in enumerate(summary_data, start=8):
        ws[f'A{i}'] = label
        ws[f'A{i}'].font = Font(name='Calibri', size=11, bold=True)
        ws[f'B{i}'] = value
        ws[f'B{i}'].font = Font(name='Calibri', size=11)
        ws[f'B{i}'].number_format = currency_format if 'UGX' in value else 'General'

    # Add stock additions section
    start_row = 14
    ws[f'A{start_row}'] = "STOCK ADDITIONS"
    ws[f'A{start_row}'].font = subtitle_font

    # Add headers
    headers = ['ID', 'Product', 'SKU', 'Category', 'Qty Added', 'Date', 'Added By', 'Old Cost', 'New Cost', 'Old Sell', 'New Sell', 'Reason']
    for i, header in enumerate(headers, start=1):
        cell = ws.cell(row=start_row+1, column=i, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = Alignment(horizontal='center')

    # Add data
    for i, stock in enumerate(stock_data, start=start_row+2):
        ws.cell(row=i, column=1, value=stock.id).font = data_font
        ws.cell(row=i, column=2, value=stock.product_name).font = data_font
        ws.cell(row=i, column=3, value=stock.sku).font = data_font
        ws.cell(row=i, column=4, value=stock.category).font = data_font
        ws.cell(row=i, column=5, value=stock.quantity_added).font = data_font
        ws.cell(row=i, column=5).number_format = '#,##0'
        ws.cell(row=i, column=6, value=stock.date_added).font = data_font
        ws.cell(row=i, column=6).number_format = date_format
        ws.cell(row=i, column=7, value=stock.added_by).font = data_font
        ws.cell(row=i, column=8, value=stock.old_cost_price).font = data_font
        ws.cell(row=i, column=8).number_format = currency_format
        ws.cell(row=i, column=9, value=stock.new_cost_price).font = data_font
        ws.cell(row=i, column=9).number_format = currency_format
        ws.cell(row=i, column=10, value=stock.old_selling_price).font = data_font
        ws.cell(row=i, column=10).number_format = currency_format
        ws.cell(row=i, column=11, value=stock.new_selling_price).font = data_font
        ws.cell(row=i, column=11).number_format = currency_format
        ws.cell(row=i, column=12, value=stock.price_change_reason).font = data_font

        # Add borders to data cells
        for j in range(1, 13):
            ws.cell(row=i, column=j).border = thin_border

    # Auto-adjust column widths based on content for stock additions
    for col in range(1, 13):
        max_length = 0
        column_letter = get_column_letter(col)

        for row in range(start_row+1, start_row+1+len(stock_data)+1):
            cell = ws.cell(row=row, column=col)
            if cell.value:
                try:
                    # For numbers, use a reasonable width
                    if isinstance(cell.value, (int, float)):
                        cell_length = 12
                    else:
                        cell_length = len(str(cell.value))

                    if cell_length > max_length:
                        max_length = cell_length
                except:
                    pass

        # Set the column width with some padding
        adjusted_width = (max_length + 2) * 1.2
        ws.column_dimensions[column_letter].width = min(adjusted_width, 50)  # Cap at 50 to prevent overly wide columns

    # Set row height for better readability
    for row in range(start_row+1, start_row+1+len(stock_data)+1):
        ws.row_dimensions[row].height = 20  # Set row height

    # Add current stock levels section
    start_row = ws.max_row + 3
    ws[f'A{start_row}'] = "CURRENT STOCK LEVELS"
    ws[f'A{start_row}'].font = subtitle_font

    # Add headers
    headers = ['Product', 'SKU', 'Category', 'Current Stock', 'Cost Price', 'Selling Price', 'Total Value', 'Status']
    for i, header in enumerate(headers, start=1):
        cell = ws.cell(row=start_row+1, column=i, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = Alignment(horizontal='center')

    # Add data
    for i, product in enumerate(current_stock, start=start_row+2):
        # Determine stock status
        if product.quantity_in_stock == 0:
            status = "Out of Stock"
            status_color = 'FFFF5252'  # Red
        elif product.quantity_in_stock <= product.low_stock_threshold:
            status = "Low Stock"
            status_color = 'FFFFC107'  # Yellow
        else:
            status = "In Stock"
            status_color = 'FF4CAF50'  # Green

        ws.cell(row=i, column=1, value=product.name).font = data_font
        ws.cell(row=i, column=2, value=product.sku).font = data_font
        ws.cell(row=i, column=3, value=product.category).font = data_font
        ws.cell(row=i, column=4, value=product.quantity_in_stock).font = data_font
        ws.cell(row=i, column=4).number_format = '#,##0'
        ws.cell(row=i, column=5, value=product.cost_price).font = data_font
        ws.cell(row=i, column=5).number_format = currency_format
        ws.cell(row=i, column=6, value=product.selling_price).font = data_font
        ws.cell(row=i, column=6).number_format = currency_format
        ws.cell(row=i, column=7, value=product.quantity_in_stock * product.cost_price).font = data_font
        ws.cell(row=i, column=7).number_format = currency_format
        ws.cell(row=i, column=8, value=status).font = Font(name='Calibri', size=10, bold=True)
        ws.cell(row=i, column=8).fill = PatternFill(start_color=status_color, end_color=status_color, fill_type='solid')

        # Add borders to data cells
        for j in range(1, 9):
            ws.cell(row=i, column=j).border = thin_border

    # Auto-adjust column widths based on content for current stock levels
    for col in range(1, 9):
        max_length = 0
        column_letter = get_column_letter(col)

        for row in range(start_row+1, start_row+1+len(current_stock)+1):
            cell = ws.cell(row=row, column=col)
            if cell.value:
                try:
                    # For numbers, use a reasonable width
                    if isinstance(cell.value, (int, float)):
                        cell_length = 12
                    else:
                        cell_length = len(str(cell.value))

                    if cell_length > max_length:
                        max_length = cell_length
                except:
                    pass

        # Set the column width with some padding
        adjusted_width = (max_length + 2) * 1.2
        ws.column_dimensions[column_letter].width = min(adjusted_width, 50)  # Cap at 50 to prevent overly wide columns

    # Set row height for better readability
    for row in range(start_row+1, start_row+1+len(current_stock)+1):
        ws.row_dimensions[row].height = 20  # Set row height

    # Add footer
    footer_row = ws.max_row + 2
    ws.merge_cells(f'A{footer_row}:L{footer_row}')
    ws[f'A{footer_row}'] = "© KERON MOTORS LTD | Contact: +256 783170177 | Location: Jinja | Mbarara | Masaka"
    ws[f'A{footer_row}'].font = Font(name='Calibri', size=9, color='546E7A')
    ws[f'A{footer_row}'].alignment = Alignment(horizontal='center')

    # Save the workbook with error handling
    try:
        wb.save(temp_file.name)
    except Exception as e:
        # If there's an error saving the file, create a new temp file
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx')
        temp_file.close()
        wb.save(temp_file.name)

    # Read the file and create response
    with open(temp_file.name, 'rb') as f:
        file_data = f.read()

    # Delete the temporary file
    os.unlink(temp_file.name)

    # Create the response
    response = make_response(file_data)
    response.headers['Content-Type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    response.headers['Content-Disposition'] = f'attachment; filename=stock_report_{start_date.strftime("%Y%m%d")}_to_{end_date.strftime("%Y%m%d")}.xlsx'

    return response