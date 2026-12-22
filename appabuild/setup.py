"""
Setup everything required to build an ImpactModel
"""
from typing import Optional

import bw2data as bd

from appabuild.config.appa_lca import AppaLCAConfig
from appabuild.database.databases import (
    BafuDatabase,
    EcoInventDatabase,
    ForegroundDatabase,
    ImpactProxiesDatabase,
)
from appabuild.logger import logger
from appabuild.model.builder import ImpactModelBuilder


def initialize(appabuild_config_path: str) -> ForegroundDatabase:
    """
    Initialize a Brightway environment (background and foreground databases).
    :param appabuild_config_path: generic information required by Appa Build to be initialized, such
    as location of EcoInvent or name of Brightway project. This config file should
    remain the same for all your LCAs.
    :return: the initialized foreground database
    """

    appabuild_config = AppaLCAConfig.from_yaml(appabuild_config_path)

    if appabuild_config.databases.ecoinvent is not None:
        ecoinvent_version = appabuild_config.databases.ecoinvent.version
        ecoinvent_system_model = appabuild_config.databases.ecoinvent.system_model
        logger.info(
            f"Loading EcoInvent database {ecoinvent_version}-{ecoinvent_system_model}..."
        )
    else:
        ecoinvent_version = None
        ecoinvent_system_model = None
        logger.info("No EcoInvent database in LCA conf.")
    if appabuild_config.databases.bafu is not None:
        bafu_name = appabuild_config.databases.bafu.name
        bafu_ecospold2_datasets_path = (
            appabuild_config.databases.bafu.ecospold2_datasets_path
        )
        logger.info(
            f"Loading BAFU database under name {bafu_name} with datasets in {bafu_ecospold2_datasets_path}"
        )
    else:
        bafu_name = None
        bafu_ecospold2_datasets_path = None
        logger.info("No BAFU database in LCA conf.")
    return project_setup(
        project_name=appabuild_config.project_name,
        ecoinvent_version=ecoinvent_version,
        ecoinvent_system_model=ecoinvent_system_model,
        bafu_name=bafu_name,
        bafu_ecospold2_datasets_path=bafu_ecospold2_datasets_path,
        replace_bg=appabuild_config.replace_bg,
        foreground_name=appabuild_config.databases.foreground.name,
        foreground_path=appabuild_config.databases.foreground.path,
    )


def build(
    lca_config_path: str, foreground_database: Optional[ForegroundDatabase] = None
):
    """
    Build an impact model for the configured functional unit and save it to the disk (to the location configured in the file).
    :param lca_config_path: information about the current LCA, such as functional unit,
    list of methods.
    :param foreground_database: database containing the LCA functional unit
    :return the impact model
    """

    impact_model_builder = ImpactModelBuilder.from_yaml(lca_config_path)

    logger.info("Start building the impact model")
    impact_model = impact_model_builder.build_impact_model(foreground_database)
    logger.info("Impact model successfully built")

    impact_model.to_yaml(impact_model_builder.output_path)

    return impact_model


def project_setup(
    project_name: str,
    foreground_name: str,
    foreground_path: str,
    ecoinvent_version: Optional[str] = None,
    ecoinvent_system_model: Optional[str] = None,
    bafu_name: Optional[str] = None,
    bafu_ecospold2_datasets_path: Optional[str] = None,
    replace_bg: Optional[bool] = False,
) -> ForegroundDatabase:
    """
    Triggers all Brightway functions and database import necessary to build an Impact
    Model.
    :param project_name: Brightway project name.
    :param foreground_name: how user database is referred to.
    :param foreground_path: path to folder containing user datasets.
    :param ecoinvent_version: EcoInvent version
    :param ecoinvent_system_model: EcoInvent system model
    :param bafu_name: how BAFU database is referred to
    :param bafu_ecospold2_datasets_path: path directory containing the .spold datasets
    :param replace_bg: if set to True, LCIA methods, biosphere DB and EcoInvent DB will
    be recreated.
    """
    bd.projects.set_current(project_name)
    databases = []
    if ecoinvent_version is not None and ecoinvent_system_model is not None:
        ecoinvent_database = EcoInventDatabase(
            version=ecoinvent_version,
            system_model=ecoinvent_system_model,
            replace=replace_bg,
        )
        proxy_database = ImpactProxiesDatabase(
            ecoinvent_database.biosphere_name,
            replace=replace_bg,
        )
        databases += [ecoinvent_database, proxy_database]
    elif bafu_name is not None and bafu_ecospold2_datasets_path is not None:
        bafu_database = BafuDatabase(
            name=bafu_name,
            ecospold2_datasets_path=bafu_ecospold2_datasets_path,
            replace=replace_bg,
        )
        proxy_database = ImpactProxiesDatabase(
            bafu_database.biosphere_name, replace=replace_bg
        )
        databases += [bafu_database, proxy_database]
    else:
        proxy_database = ImpactProxiesDatabase(
            biosphere_name=None,
            replace=replace_bg,
        )
        databases += [proxy_database]
    foreground_database = ForegroundDatabase(
        name=foreground_name,
        path=foreground_path,
    )
    databases += [
        foreground_database,
    ]

    for external_database in databases:
        external_database.execute_at_startup()

    return foreground_database
